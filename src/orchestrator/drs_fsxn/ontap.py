"""Minimal ONTAP REST client (stdlib only) for the operations this solution needs."""

import base64
import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


class OntapError(Exception):
    pass


class OntapConnectionError(OntapError):
    """The management endpoint could not be reached (as opposed to an HTTP error answer)."""


CONNECT_RETRY_SECONDS = 10      # pause between attempts while the endpoint is unreachable (GET only)
JOB_POLL_SECONDS = 2
JOB_TIMEOUT_SECONDS = 300
QUEUE_POLL_SECONDS = 5
QUEUE_TIMEOUT_SECONDS = 300


class OntapClient:
    def __init__(self, host, username, password, verify_tls=False, timeout=30, connect_wait=150,
                 sleep=time.sleep, clock=time.time):
        self.base = f"https://{host}/api"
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
        # L-33: the management endpoint follows FSxN's active AZ; during a Multi-AZ failover it is
        # unreachable for a while. Idempotent GETs wait for it; mutations never retry (fail closed).
        self.connect_wait, self._sleep, self._clock = connect_wait, sleep, clock

    # ------------------------------------------------------------------ http
    def _request(self, method, path, params=None, body=None):
        deadline = self._clock() + (self.connect_wait if method == "GET" else 0)
        while True:
            try:
                return self._request_once(method, path, params, body)
            except OntapConnectionError:
                if self._clock() >= deadline:
                    raise
                self._sleep(CONNECT_RETRY_SECONDS)

    def _request_once(self, method, path, params=None, body=None):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers=self.headers)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=self.timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise OntapError(f"{method} {path} -> HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            raise OntapConnectionError(f"{method} {path} -> {getattr(e, 'reason', e)}") from e

    def _wait_job(self, resp, timeout=JOB_TIMEOUT_SECONDS):
        job = (resp or {}).get("job")
        if not job:
            return resp
        uuid = job["uuid"]
        deadline = self._clock() + timeout
        while self._clock() < deadline:
            j = self._request("GET", f"/cluster/jobs/{uuid}", {"fields": "state,message,code"})
            if j.get("state") == "success":
                return j
            if j.get("state") == "failure":
                raise OntapError(f"ONTAP job {uuid} failed: {j.get('message')} (code {j.get('code')})")
            self._sleep(JOB_POLL_SECONDS)
        raise OntapError(f"ONTAP job {uuid} timed out")

    def get(self, path, **params):
        return self._request("GET", path, params)

    def records(self, path, **params):
        params.setdefault("max_records", 1000)
        return self._request("GET", path, params).get("records", [])

    def post(self, path, body):
        return self._wait_job(self._request("POST", path, None, body))

    def patch(self, path, body):
        return self._wait_job(self._request("PATCH", path, None, body))

    def delete(self, path):
        return self._wait_job(self._request("DELETE", path))

    # --------------------------------------------------------------- volumes
    def volume(self, svm, name, fields="uuid,name,comment,clone,state,space"):
        recs = self.records("/storage/volumes", **{"svm.name": svm, "name": name, "fields": fields})
        return recs[0] if recs else None

    def volumes(self, svm, name_glob, fields="uuid,name,comment,clone,state"):
        return self.records("/storage/volumes", **{"svm.name": svm, "name": name_glob, "fields": fields})

    def create_snapshot(self, volume_uuid, name, comment=""):
        self.post(f"/storage/volumes/{volume_uuid}/snapshots", {"name": name, "comment": comment})

    def snapshots(self, volume_uuid, name_glob="*"):
        return self.records(
            f"/storage/volumes/{volume_uuid}/snapshots", name=name_glob, fields="uuid,name,create_time,comment,snaplock_expiry_time"
        )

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

    def create_flexclone(self, svm, clone_name, parent_volume, parent_snapshot, comment):
        # ONTAP rejects qos.policy on FlexClone creation (error 918247); use set_volume_qos afterwards.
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
        self.patch(f"/storage/volumes/{volume_uuid}", {"state": "offline"})
        self.delete(f"/storage/volumes/{volume_uuid}")

    def purge_recovery_queue(self, svm, volume_glob):
        # Deleted volumes stay in the recovery queue (SVM volume-delete-retention-hours, 12 h on FSxN)
        # and a queued FlexClone keeps its parent snapshot locked (lab finding L-16).
        # The listing accepts a wildcard; purge needs exact names. Its job UUID is not visible in
        # /cluster/jobs (private CLI), so wait for the entries to disappear instead.
        def queued():
            return [r["volume"] for r in self.records("/private/cli/volume/recovery-queue", vserver=svm, volume=volume_glob)]

        names = queued()
        for name in names:
            self._request("POST", "/private/cli/volume/recovery-queue/purge", None, {"vserver": svm, "volume": name})
        deadline = self._clock() + QUEUE_TIMEOUT_SECONDS
        while names and queued():
            if self._clock() > deadline:
                raise OntapError(f"recovery-queue purge of {volume_glob} did not complete")
            self._sleep(QUEUE_POLL_SECONDS)
        return bool(names)

    # ------------------------------------------------- snapshot policies (#180)
    def snapshot_policy(self, svm, name):
        recs = self.records("/storage/snapshot-policies", **{"svm.name": svm, "name": name, "fields": "uuid,name,enabled,copies"})
        return recs[0] if recs else None

    def create_snapshot_policy(self, svm, name, copies):
        self.post("/storage/snapshot-policies", {"name": name, "svm": {"name": svm}, "enabled": True, "copies": copies})

    def restore_file(self, svm, volume, snapshot, path):
        """Single-file SnapRestore (ONTAP CLI passthrough): restores one file, such as a LUN, in place from a
        snapshot and keeps every newer snapshot. path is relative to the volume root, for example /lun0."""
        self._request("POST", "/private/cli/volume/snapshot/restore-file", None,
                      {"vserver": svm, "volume": volume, "snapshot": snapshot, "path": path})

    def set_lun_online(self, lun_uuid):
        self.patch(f"/storage/luns/{lun_uuid}", {"enabled": True})

    def set_lun_offline(self, lun_uuid):
        self.patch(f"/storage/luns/{lun_uuid}", {"enabled": False})

    def enable_snapshot_policy(self, policy_uuid):
        self.patch(f"/storage/snapshot-policies/{policy_uuid}", {"enabled": True})

    def add_policy_schedule(self, policy_uuid, copy):
        self.post(f"/storage/snapshot-policies/{policy_uuid}/schedules", copy)

    def patch_policy_schedule(self, policy_uuid, schedule_uuid, body):
        self.patch(f"/storage/snapshot-policies/{policy_uuid}/schedules/{schedule_uuid}", body)

    def set_volume_snapshot_policy(self, volume_uuid, policy, enable_locking=True):
        body = {"snapshot_policy": {"name": policy}}
        if enable_locking:
            body["snapshot_locking_enabled"] = True
        self.patch(f"/storage/volumes/{volume_uuid}", body)

    def disable_snapshot_locking(self, volume_uuid):
        # ONTAP refuses (524849) while the volume holds an unexpired locked snapshot.
        self.patch(f"/storage/volumes/{volume_uuid}", {"snapshot_locking_enabled": False})

    def set_cg_snapshot_policy(self, cg_uuid, policy):
        self.patch(f"/application/consistency-groups/{cg_uuid}", {"snapshot_policy": {"name": policy}})

    # --------------------------------------------------------- consistency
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
        # Removes the consistency group only; its volumes are kept.
        self.delete(f"/application/consistency-groups/{cg_uuid}")

    def cg(self, svm, name):
        recs = self.records("/application/consistency-groups",
                            **{"svm.name": svm, "name": name, "fields": "uuid,name,volumes.name,snapshot_policy"})
        return recs[0] if recs else None

    def list_cgs(self, svm):
        return self.records("/application/consistency-groups", **{"svm.name": svm, "fields": "uuid,name,snapshot_policy"})

    def cgs_for_volume(self, svm, volume_name):
        return self.records("/application/consistency-groups",
                            **{"svm.name": svm, "volumes.name": volume_name, "fields": "uuid,name"})

    def cg_snapshots(self, cg_uuid, name_glob="*"):
        return self.records(f"/application/consistency-groups/{cg_uuid}/snapshots", name=name_glob,
                            fields="uuid,name,comment")

    def delete_cg_snapshot(self, cg_uuid, snapshot_uuid):
        # CG-owned snapshots cannot be deleted per volume ("locked", code 1638555; lab finding L-15).
        self.delete(f"/application/consistency-groups/{cg_uuid}/snapshots/{snapshot_uuid}")

    def create_cg_snapshot(self, cg_uuid, name, comment=""):
        self.post(f"/application/consistency-groups/{cg_uuid}/snapshots", {"name": name, "comment": comment})

    # ------------------------------------------------------------------ QoS
    def ensure_qos_policy(self, svm, name, max_iops, max_mbps):
        recs = self.records("/storage/qos/policies", **{"svm.name": svm, "name": name})
        if recs:
            return
        self.post(
            "/storage/qos/policies",
            {
                "name": name,
                "svm": {"name": svm},
                "fixed": {"max_throughput_iops": int(max_iops), "max_throughput_mbps": int(max_mbps)},
            },
        )

    # ------------------------------------------------------------------ SAN
    def luns(self, svm, **filters):
        params = {"svm.name": svm, "fields": "uuid,name,serial_number,location,os_type,space.size"}
        params.update(filters)
        return self.records("/storage/luns", **params)

    def luns_for_iqn(self, svm, iqn):
        """LUNs mapped to any igroup that contains this initiator (the host's production LUNs)."""
        out = {}
        for g in self.igroups_with_initiator(svm, iqn):
            for m in self.lun_maps(svm, **{"igroup.name": g["name"]}):
                out[m["lun"]["name"]] = {"igroup": g["name"], "lunId": m.get("logical_unit_number")}
        if not out:
            return []
        # Client-side filter: serial numbers may contain ONTAP query operators (* | ! etc.).
        return [{**lun, **out[lun["name"]]} for lun in self.luns(svm) if lun["name"] in out]

    def iscsi_lifs(self, svm):
        recs = self.records(
            "/network/ip/interfaces", **{"svm.name": svm, "services": "data_iscsi", "fields": "ip.address,state"}
        )
        return sorted(r["ip"]["address"] for r in recs if r.get("ip"))

    def create_lun(self, svm, path, size_bytes, os_type="windows_2008"):
        self.post(
            "/storage/luns",
            {"svm": {"name": svm}, "name": path, "os_type": os_type, "space": {"size": int(size_bytes)}},
        )

    def igroup(self, svm, name):
        recs = self.records("/protocols/san/igroups", **{"svm.name": svm, "name": name, "fields": "uuid,name,initiators"})
        return recs[0] if recs else None

    def igroups_with_initiator(self, svm, iqn):
        return self.records(
            "/protocols/san/igroups", **{"svm.name": svm, "initiators.name": iqn, "fields": "uuid,name,initiators"}
        )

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
        # Forced removal is the fence: the old host loses access even with live sessions.
        path = f"/protocols/san/igroups/{igroup_uuid}/initiators/{urllib.parse.quote(iqn, safe='')}"
        return self._wait_job(self._request("DELETE", path, {"allow_delete_while_mapped": "true"}))

    def delete_igroup(self, igroup_uuid):
        self.delete(f"/protocols/san/igroups/{igroup_uuid}")

    def lun_maps(self, svm, **filters):
        params = {"svm.name": svm, "fields": "lun,igroup,logical_unit_number"}
        params.update(filters)
        return self.records("/protocols/san/lun-maps", **params)

    def map_lun(self, svm, lun_path, igroup_name, lun_id=None):
        body = {"svm": {"name": svm}, "lun": {"name": lun_path}, "igroup": {"name": igroup_name}}
        if lun_id is not None:
            body["logical_unit_number"] = int(lun_id)
        self.post("/protocols/san/lun-maps", body)

    def unmap_lun(self, lun_uuid, igroup_uuid):
        self.delete(f"/protocols/san/lun-maps/{lun_uuid}/{igroup_uuid}")

    def iscsi_cli_sessions(self, svm, iqn):
        """Sessions of one initiator with the tpgroup and tsih that a shutdown needs (private CLI passthrough,
        `vserver iscsi session show`). Filtered again here: a shutdown must never reach another initiator."""
        rows = self.records("/private/cli/vserver/iscsi/session",
                            **{"vserver": svm, "initiator-name": iqn, "fields": "tpgroup,tsih,initiator-name"})
        want = (iqn or "").lower()
        return [r for r in rows
                if str(r.get("initiator_name") or r.get("initiator-name") or "").lower() == want
                and r.get("tpgroup") is not None and r.get("tsih") is not None]

    def shutdown_iscsi_session(self, svm, tpgroup, tsih):
        """`vserver iscsi session shutdown` (#151 T6: works as fsxadmin without a privilege parameter)."""
        self._request("POST", "/private/cli/vserver/iscsi/session/shutdown", None,
                      {"vserver": svm, "tpgroup": tpgroup, "tsih": tsih})

    def iscsi_sessions(self, svm):
        return self.records(
            "/protocols/san/iscsi/sessions",
            **{"svm.name": svm, "fields": "initiator,connections,igroups,tsih"},
        )
