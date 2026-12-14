"""Minimal ONTAP REST client (stdlib only) for the operations this solution needs.

How it talks to ONTAP:
  - Every call goes through _request. A GET that cannot reach the management endpoint is retried for up to
    connect_wait seconds (L-33: the endpoint follows FSxN's active AZ and is unreachable during a Multi-AZ failover).
    A POST, PATCH or DELETE is sent once and never retried: a change must not be applied twice (fail closed).
  - ONTAP answers a long-running POST, PATCH or DELETE with a job; post/patch/delete wait for it (_wait_job).
  - A collection GET (get, records) follows _links.next to the last page (#280), so a session gate, fence or LUN list
    never works from a partial page; past MAX_PAGES it fails.
  - Some operations exist only in the ONTAP CLI. They go through the CLI passthrough under /private/cli.

Lab findings referenced below (docs/validation/evidence.md):
  L-15  ONTAP rejects a QoS policy when a FlexClone is created; it is set afterwards.
  L-16  Deleted clones wait 12 h in the SVM recovery queue and pin their parent snapshot; consistency-group
        snapshots are deleted through the consistency-group API.
  L-33  The management endpoint follows FSxN's active AZ.
"""

import base64
import http.client
import json
import ssl
import time
import urllib.parse


class OntapError(Exception):
    """ONTAP answered with an HTTP error, or a job failed or timed out."""


class _StaleConnection(Exception):
    """A kept-alive connection the endpoint had closed; the GET is sent once more on a new one."""


class OntapConnectionError(OntapError):
    """The management endpoint could not be reached (as opposed to an HTTP error answer)."""


CONNECT_RETRY_SECONDS = 10      # pause between attempts while the endpoint is unreachable (GET only)
JOB_POLL_SECONDS = 2            # _wait_job: pause between job status reads
JOB_TIMEOUT_SECONDS = 300
QUEUE_POLL_SECONDS = 5          # purge_recovery_queue: pause between queue reads
QUEUE_TIMEOUT_SECONDS = 300
MAX_PAGES = 50                  # #280: a collection read follows _links.next at most this many pages, then fails


class OntapClient:
    def __init__(self, host, username, password, verify_tls=False, timeout=30, connect_wait=150,
                 sleep=time.sleep, clock=time.time):
        self.host = host
        token = base64.b64encode(f"{username}:{password}".encode()).decode()
        self.headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        self.ctx = ssl.create_default_context()
        if not verify_tls:
            # FSxN management endpoints present a self-signed certificate by default.
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE
        self.timeout = timeout
        # L-33: how long a GET waits for an unreachable endpoint. Mutations never retry (fail closed).
        self.connect_wait, self._sleep, self._clock = connect_wait, sleep, clock
        # #290: after a GET used up its whole wait, the endpoint counts as down for another connect_wait seconds:
        # later requests fail at once instead of each waiting again (one dead file system starved the others).
        self._down_until = None
        # #328: GETs share one kept-alive TLS connection (a status-page refresh or ladder_check makes dozens).
        self._conn = None

    # ------------------------------------------------------------------ http
    def _request(self, method, path, params=None, body=None):
        """Send one request. Only a GET is retried, and only while the endpoint is unreachable (connect_wait). An
        endpoint that a GET waited for in vain is not waited for again until connect_wait has passed (#290)."""
        if self._down_until is not None and self._clock() < self._down_until:
            raise OntapConnectionError(f"{method} {path} -> endpoint still unreachable (a request waited "
                                       f"{self.connect_wait} s for it in vain); not retried yet")
        deadline = self._clock() + (self.connect_wait if method == "GET" else 0)
        while True:
            try:
                answer = self._request_once(method, path, params, body)
                self._down_until = None
                return answer
            except OntapConnectionError:
                if self._clock() >= deadline:
                    if method == "GET":
                        self._down_until = self._clock() + self.connect_wait
                    raise
                self._sleep(CONNECT_RETRY_SECONDS)

    def _request_once(self, method, path, params=None, body=None):
        """One HTTP request. Returns the JSON answer ({} when empty); OntapError for an HTTP error,
        OntapConnectionError when the endpoint cannot be reached.

        #328: a GET reuses the client's kept-alive connection and, when the endpoint had closed it, sends once more on a
        new one. Any other method gets a fresh connection and is never sent twice: a write the endpoint may already
        have applied must not be repeated."""
        target = "/api" + path + ("?" + urllib.parse.urlencode(params) if params else "")
        data = json.dumps(body).encode() if body is not None else None
        if method != "GET":
            return self._exchange(self._connect(), method, path, target, data, keep=False)
        reused = self._conn is not None
        if not reused:
            self._conn = self._connect()
        try:
            return self._exchange(self._conn, method, path, target, data, keep=True)
        except _StaleConnection:
            if not reused:
                raise OntapConnectionError(f"{method} {path} -> connection closed by the endpoint") from None
            self._conn = self._connect()
            return self._exchange(self._conn, method, path, target, data, keep=True)

    def _connect(self):
        return http.client.HTTPSConnection(self.host, context=self.ctx, timeout=self.timeout)

    def _exchange(self, conn, method, path, target, data, keep):
        """Send on conn and read the whole answer. _StaleConnection: the endpoint had closed a kept-alive connection
        before answering (only raised for keep=True)."""
        try:
            conn.request(method, target, body=data, headers=self.headers)
            response = conn.getresponse()
            raw = response.read()
        except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as e:
            self._drop(conn)
            if keep:
                raise _StaleConnection() from e
            raise OntapConnectionError(f"{method} {path} -> {e}") from e
        except (OSError, http.client.HTTPException) as e:  # refused, unreachable, timed out, TLS or protocol error
            self._drop(conn)
            raise OntapConnectionError(f"{method} {path} -> {e}") from e
        if not keep or response.will_close:
            self._drop(conn)
        if response.status >= 400:
            raise OntapError(f"{method} {path} -> HTTP {response.status}: {raw.decode(errors='replace')}")
        return json.loads(raw) if raw else {}

    def _drop(self, conn):
        conn.close()
        if conn is self._conn:
            self._conn = None

    def _wait_job(self, response, timeout=JOB_TIMEOUT_SECONDS):
        """When ONTAP answered with a job, wait until it succeeds (OntapError if it fails or times out).

        Returns the finished job, or the answer itself when there was no job.
        """
        job = (response or {}).get("job")
        if not job:
            return response
        uuid = job["uuid"]
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            status = self._request("GET", f"/cluster/jobs/{uuid}", {"fields": "state,message,code"})
            if status.get("state") == "success":
                return status
            if status.get("state") == "failure":
                raise OntapError(f"ONTAP job {uuid} failed: {status.get('message')} (code {status.get('code')})")
            self._sleep(JOB_POLL_SECONDS)
        raise OntapError(f"ONTAP job {uuid} timed out")

    def get(self, path, **params):
        """A GET. For a collection, every page (#280): ONTAP returns a partial page with `_links.next` past
        max_records or when its return_timeout runs out, and a missed page would silently drop sessions or LUNs. The
        answer is the first page with the later pages' records appended and num_records updated."""
        answer = self._request("GET", path, params)
        if not isinstance(answer, dict) or "records" not in answer:
            return answer
        records, pages, link = list(answer.get("records") or []), 1, self._next_page(answer)
        if not link:
            return answer  # one page: as ONTAP sent it
        while link:
            if pages >= MAX_PAGES:
                raise OntapError(f"GET {path}: more than {MAX_PAGES} pages; refusing a partial list")
            page = self._request("GET", link)
            records += page.get("records") or []
            pages, link = pages + 1, self._next_page(page)
        out = {**answer, "records": records, "num_records": len(records)}
        out.pop("_links", None)
        return out

    @staticmethod
    def _next_page(answer):
        """The path (below /api) of the next page, or None. Only a path on this endpoint is followed."""
        href = (((answer or {}).get("_links") or {}).get("next") or {}).get("href")
        if not href:
            return None
        if not href.startswith("/api/"):
            raise OntapError(f"unexpected next-page link {href!r}; refusing a partial list")
        return href[len("/api"):]

    def records(self, path, **params):
        """The `records` of a collection GET, every page (#280), 1000 per page unless max_records is given."""
        params.setdefault("max_records", 1000)
        return self.get(path, **params).get("records", [])

    def post(self, path, body):
        return self._wait_job(self._request("POST", path, None, body))

    def patch(self, path, body):
        return self._wait_job(self._request("PATCH", path, None, body))

    def delete(self, path):
        return self._wait_job(self._request("DELETE", path))

    # --------------------------------------------------------------- volumes
    def volume(self, svm, name, fields="uuid,name,comment,clone,state,space"):
        """The volume called `name`, or None."""
        found = self.records("/storage/volumes", **{"svm.name": svm, "name": name, "fields": fields})
        return found[0] if found else None

    def volumes(self, svm, name_glob, fields="uuid,name,comment,clone,state"):
        return self.records("/storage/volumes", **{"svm.name": svm, "name": name_glob, "fields": fields})

    def create_flexclone(self, svm, clone_name, parent_volume, parent_snapshot, comment):
        # L-15: ONTAP rejects qos.policy here (error 918247); set_volume_qos sets it afterwards.
        body = {
            "name": clone_name,
            "svm": {"name": svm},
            "comment": comment,
            "clone": {
                "is_flexclone": True,
                "parent_volume": {"name": parent_volume},
                "parent_snapshot": {"name": parent_snapshot},
            },
        }
        self.post("/storage/volumes", body)

    def set_volume_state(self, volume_uuid, state):
        self.patch(f"/storage/volumes/{volume_uuid}", {"state": state})

    def set_volume_qos(self, volume_uuid, qos_policy):
        self.patch(f"/storage/volumes/{volume_uuid}", {"qos": {"policy": {"name": qos_policy}}})

    def delete_volume(self, volume_uuid):
        """Take the volume offline, then delete it."""
        self.patch(f"/storage/volumes/{volume_uuid}", {"state": "offline"})
        self.delete(f"/storage/volumes/{volume_uuid}")

    def purge_recovery_queue(self, svm, volume_glob):
        """L-16: purge deleted volumes matching volume_glob from the SVM recovery queue. True when any was queued.

        Deleted volumes stay in the recovery queue (SVM volume-delete-retention-hours, 12 h on FSxN), and a queued
        FlexClone keeps its parent snapshot locked. The listing accepts a wildcard; purge needs exact names. The
        purge's job UUID is not visible in /cluster/jobs (private CLI), so wait for the entries to disappear instead.
        """
        def queued():
            rows = self.records("/private/cli/volume/recovery-queue", vserver=svm, volume=volume_glob)
            return [row["volume"] for row in rows]

        names = queued()
        for name in names:
            self._request("POST", "/private/cli/volume/recovery-queue/purge", None, {"vserver": svm, "volume": name})
        deadline = self._clock() + QUEUE_TIMEOUT_SECONDS
        while names and queued():
            if self._clock() > deadline:
                raise OntapError(f"recovery-queue purge of {volume_glob} did not complete")
            self._sleep(QUEUE_POLL_SECONDS)
        return bool(names)

    # ------------------------------------------------------------- snapshots
    def create_snapshot(self, volume_uuid, name, comment=""):
        self.post(f"/storage/volumes/{volume_uuid}/snapshots", {"name": name, "comment": comment})

    def snapshots(self, volume_uuid, name_glob="*"):
        return self.records(f"/storage/volumes/{volume_uuid}/snapshots", name=name_glob,
                            fields="uuid,name,create_time,comment,snaplock_expiry_time")

    def set_snapshot_expiry(self, volume_uuid, snapshot_uuid, expiry_iso):
        """#180: extend a snapshot's lock. Never shortens it: an earlier time than the current lock is refused."""
        from .logic import parse_iso  # local: keeps the client free of the rules module at import time
        path = f"/storage/volumes/{volume_uuid}/snapshots/{snapshot_uuid}"
        current = (self.get(path, fields="snaplock_expiry_time") or {}).get("snaplock_expiry_time")
        if current and parse_iso(current) > parse_iso(expiry_iso):
            raise ValueError(f"refusing to shorten the lock of snapshot {snapshot_uuid} ({current} -> {expiry_iso})")
        self.patch(path, {"snaplock_expiry_time": expiry_iso})

    def delete_snapshot(self, volume_uuid, snapshot_uuid):
        self.delete(f"/storage/volumes/{volume_uuid}/snapshots/{snapshot_uuid}")

    def restore_file(self, svm, volume, snapshot, path):
        """Single-file SnapRestore (ONTAP CLI passthrough): restores one file, such as a LUN, in place from a
        snapshot and keeps every newer snapshot. path is relative to the volume root, for example /lun0."""
        self._request("POST", "/private/cli/volume/snapshot/restore-file", None,
                      {"vserver": svm, "volume": volume, "snapshot": snapshot, "path": path})

    # ------------------------------------------------- snapshot policies (#180)
    def snapshot_policy(self, svm, name):
        """The snapshot policy called `name`, or None."""
        found = self.records("/storage/snapshot-policies",
                             **{"svm.name": svm, "name": name, "fields": "uuid,name,enabled,copies"})
        return found[0] if found else None

    def create_snapshot_policy(self, svm, name, copies):
        self.post("/storage/snapshot-policies",
                  {"name": name, "svm": {"name": svm}, "enabled": True, "copies": copies})

    def enable_snapshot_policy(self, policy_uuid):
        self.patch(f"/storage/snapshot-policies/{policy_uuid}", {"enabled": True})

    def add_policy_schedule(self, policy_uuid, copy):
        self.post(f"/storage/snapshot-policies/{policy_uuid}/schedules", copy)

    def patch_policy_schedule(self, policy_uuid, schedule_uuid, body):
        self.patch(f"/storage/snapshot-policies/{policy_uuid}/schedules/{schedule_uuid}", body)

    def set_volume_snapshot_policy(self, volume_uuid, policy, enable_locking=True):
        """Set the volume's snapshot policy; with enable_locking, also turn snapshot locking on.

        enable_locking=False leaves locking as it is (it does not turn it off): use disable_snapshot_locking for that.
        """
        body = {"snapshot_policy": {"name": policy}}
        if enable_locking:
            body["snapshot_locking_enabled"] = True
        self.patch(f"/storage/volumes/{volume_uuid}", body)

    def disable_snapshot_locking(self, volume_uuid):
        """Turn snapshot locking off. ONTAP refuses (524849) while the volume holds an unexpired locked snapshot."""
        self.patch(f"/storage/volumes/{volume_uuid}", {"snapshot_locking_enabled": False})

    def set_cg_snapshot_policy(self, cg_uuid, policy):
        self.patch(f"/application/consistency-groups/{cg_uuid}", {"snapshot_policy": {"name": policy}})

    # --------------------------------------------------------- consistency groups
    def create_cg(self, svm, name, volumes):
        self.post(
            "/application/consistency-groups",
            {
                "svm": {"name": svm},
                "name": name,
                "volumes": [{"name": v, "provisioning_options": {"action": "add"}} for v in volumes],
            },
        )

    def delete_cg(self, cg_uuid):
        """Remove the consistency group only; its volumes are kept."""
        self.delete(f"/application/consistency-groups/{cg_uuid}")

    def cg(self, svm, name):
        """The consistency group called `name`, with its member volumes, or None."""
        found = self.records("/application/consistency-groups",
                             **{"svm.name": svm, "name": name, "fields": "uuid,name,volumes.name,snapshot_policy"})
        return found[0] if found else None

    def list_cgs(self, svm):
        return self.records("/application/consistency-groups",
                            **{"svm.name": svm, "fields": "uuid,name,snapshot_policy"})

    def cgs_for_volume(self, svm, volume_name):
        """The consistency groups that hold the volume (uuid and name only; cg() gives the members)."""
        return self.records("/application/consistency-groups",
                            **{"svm.name": svm, "volumes.name": volume_name, "fields": "uuid,name"})

    def cg_snapshots(self, cg_uuid, name_glob="*"):
        return self.records(f"/application/consistency-groups/{cg_uuid}/snapshots", name=name_glob,
                            fields="uuid,name,comment")

    def delete_cg_snapshot(self, cg_uuid, snapshot_uuid):
        """L-16: a snapshot the group owns cannot be deleted per volume ("locked", code 1638555); it goes through
        the consistency-group API."""
        self.delete(f"/application/consistency-groups/{cg_uuid}/snapshots/{snapshot_uuid}")

    def create_cg_snapshot(self, cg_uuid, name, comment=""):
        self.post(f"/application/consistency-groups/{cg_uuid}/snapshots", {"name": name, "comment": comment})

    # ------------------------------------------------------------------ QoS
    def ensure_qos_policy(self, svm, name, max_iops, max_mbps):
        """Make sure the SVM has the fixed QoS policy; returns its name (an existing one is left as it is).

        #248: policy-group names are unique across the cluster, not per SVM. When another SVM of the file system
        already has `name`, this SVM gets `<name>_<svm>`, so a single-SVM deployment keeps the plain name.
        """
        owners = {(r.get("svm") or {}).get("name")
                  for r in self.records("/storage/qos/policies", name=name, fields="svm.name")}
        if owners - {svm}:
            name = f"{name}_{svm}"
            owners = {svm} if self.records("/storage/qos/policies", **{"svm.name": svm, "name": name}) else set()
        if svm not in owners:
            self.post(
                "/storage/qos/policies",
                {
                    "name": name,
                    "svm": {"name": svm},
                    "fixed": {"max_throughput_iops": int(max_iops), "max_throughput_mbps": int(max_mbps)},
                },
            )
        return name

    # ------------------------------------------------------------------ SAN
    def luns(self, svm, **filters):
        params = {"svm.name": svm, "fields": "uuid,name,serial_number,location,os_type,space.size"}
        params.update(filters)
        return self.records("/storage/luns", **params)

    def luns_for_iqn(self, svm, iqn):
        """LUNs mapped to any igroup that contains this initiator (the host's production LUNs).

        Each LUN record also gets "igroup" (the igroup that maps it) and "lunId" (its LUN number there).
        """
        mapped = {}  # LUN path -> {"igroup", "lunId"}
        for igroup in self.igroups_with_initiator(svm, iqn):
            for lun_map in self.lun_maps(svm, **{"igroup.name": igroup["name"]}):
                mapped[lun_map["lun"]["name"]] = {"igroup": igroup["name"],
                                                  "lunId": lun_map.get("logical_unit_number")}
        if not mapped:
            return []
        # #328: only the mapped LUNs, by path, not every LUN of the SVM. A LUN path holds no ONTAP query operator
        # (* | ! etc. are not allowed in volume and LUN names); the result is still checked against `mapped`.
        found = self.luns(svm, name="|".join(sorted(mapped)))
        return [{**lun, **mapped[lun["name"]]} for lun in found if lun["name"] in mapped]

    def set_lun_online(self, lun_uuid):
        self.patch(f"/storage/luns/{lun_uuid}", {"enabled": True})

    def set_lun_offline(self, lun_uuid):
        self.patch(f"/storage/luns/{lun_uuid}", {"enabled": False})

    def iscsi_lifs(self, svm):
        """Sorted IP addresses of the SVM's iSCSI interfaces (the guest's login targets)."""
        found = self.records("/network/ip/interfaces",
                             **{"svm.name": svm, "services": "data_iscsi", "fields": "ip.address,state"})
        return sorted(r["ip"]["address"] for r in found if r.get("ip"))

    def create_lun(self, svm, path, size_bytes, os_type="windows_2008"):
        self.post(
            "/storage/luns",
            {"svm": {"name": svm}, "name": path, "os_type": os_type, "space": {"size": int(size_bytes)}},
        )

    def igroup(self, svm, name):
        """The igroup called `name`, with its initiators, or None."""
        found = self.records("/protocols/san/igroups",
                             **{"svm.name": svm, "name": name, "fields": "uuid,name,initiators"})
        return found[0] if found else None

    def igroups_with_initiator(self, svm, iqn):
        return self.records("/protocols/san/igroups",
                            **{"svm.name": svm, "initiators.name": iqn, "fields": "uuid,name,initiators"})

    def create_igroup(self, svm, name, initiators, os_type="windows"):
        self.post(
            "/protocols/san/igroups",
            {
                "svm": {"name": svm},
                "name": name,
                "os_type": os_type,
                "protocol": "iscsi",
                "initiators": [{"name": i} for i in initiators],
            },
        )

    def add_igroup_initiator(self, igroup_uuid, iqn):
        self.post(f"/protocols/san/igroups/{igroup_uuid}/initiators", {"name": iqn})

    def remove_igroup_initiator(self, igroup_uuid, iqn):
        """Forced removal, even while LUNs are mapped: this is the fence, so the old host loses LUN access even
        with live sessions."""
        path = f"/protocols/san/igroups/{igroup_uuid}/initiators/{urllib.parse.quote(iqn, safe='')}"
        return self._wait_job(self._request("DELETE", path, {"allow_delete_while_mapped": "true"}))

    def delete_igroup(self, igroup_uuid):
        self.delete(f"/protocols/san/igroups/{igroup_uuid}")

    def lun_maps(self, svm, **filters):
        params = {"svm.name": svm, "fields": "lun,igroup,logical_unit_number"}
        params.update(filters)
        return self.records("/protocols/san/lun-maps", **params)

    def map_lun(self, svm, lun_path, igroup_name, lun_id=None):
        """Map the LUN to the igroup; with lun_id, under that LUN number."""
        body = {"svm": {"name": svm}, "lun": {"name": lun_path}, "igroup": {"name": igroup_name}}
        if lun_id is not None:
            body["logical_unit_number"] = int(lun_id)
        self.post("/protocols/san/lun-maps", body)

    def unmap_lun(self, lun_uuid, igroup_uuid):
        self.delete(f"/protocols/san/lun-maps/{lun_uuid}/{igroup_uuid}")

    # ------------------------------------------------------------------ iSCSI sessions
    def iscsi_sessions(self, svm):
        return self.records(
            "/protocols/san/iscsi/sessions",
            **{"svm.name": svm, "fields": "initiator,connections,igroups,tsih"},
        )

    def iscsi_cli_sessions(self, svm, iqn):
        """Sessions of one initiator with the tpgroup and tsih that a shutdown needs (private CLI passthrough,
        `vserver iscsi session show`). Filtered again here: a shutdown must never reach another initiator."""
        rows = self.records("/private/cli/vserver/iscsi/session",
                            **{"vserver": svm, "initiator-name": iqn, "fields": "tpgroup,tsih,initiator-name"})
        wanted = (iqn or "").lower()
        return [row for row in rows
                # the initiator field is read under either spelling
                if str(row.get("initiator_name") or row.get("initiator-name") or "").lower() == wanted
                and row.get("tpgroup") is not None and row.get("tsih") is not None]

    def shutdown_iscsi_session(self, svm, tpgroup, tsih):
        """`vserver iscsi session shutdown` (#151 T6: works as fsxadmin without a privilege parameter)."""
        self._request("POST", "/private/cli/vserver/iscsi/session/shutdown", None,
                      {"vserver": svm, "tpgroup": tpgroup, "tsih": tsih})
