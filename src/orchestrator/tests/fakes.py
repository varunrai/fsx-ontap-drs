"""In-memory fakes for ONTAP and AWS used by the unit tests."""

import itertools
from datetime import datetime, timezone
from drs_fsxn.ontap import OntapError

_ids = itertools.count(1)


def _uuid():
    return f"uuid-{next(_ids)}"


class FakeOntap:
    def __init__(self, svm="svm1"):
        self.svm = svm
        self.vols = {}       # name -> dict
        self.snaps = {}      # vol uuid -> list
        self.luns_ = {}      # path -> dict
        self.igroups = {}    # name -> dict
        self.maps = []       # list of dict
        self.sessions = []
        self.cgs = {}
        self.qos = set()
        self.recovery_queue = []
        self.calls = []
        self.cli_sessions = []
        self.cli_sessions_error = None
        self.relogin_after_shutdown = None
        self._serial = itertools.count(1000)
        self.lock_now = lambda: datetime.now(timezone.utc)  # build() points this at the test clock
        self.policies = {}           # snapshot policy name -> dict
        self.ignore_locking = False  # simulate a file system where snapshot locking does not take
        self.restore_leaves_offline = False  # simulate ONTAP leaving a restored LUN offline
        self.refuse_unlock = False   # #201: a locked snapshot landed on the volume, ONTAP refuses locking off (524849)
        self.policy_patch_ignored = set()  # volume names whose snapshot policy PATCH does not take
        self.policy_patch_error = {}  # volume name -> exception the snapshot policy PATCH raises
        self.refuse_delete_while_locking = set()  # lab run 9: refused (525058) while locking is on, even if expired

    # helpers to build state
    def add_volume(self, name, comment="", flexclone=False, parent=None):
        v = {"uuid": _uuid(), "name": name, "comment": comment,
             "clone": {"is_flexclone": flexclone, **({"parent_volume": {"name": parent}} if parent else {})}}
        self.vols[name] = v
        self.snaps[v["uuid"]] = []
        return v

    def add_lun(self, path, serial=None):
        vol = path.split("/")[2]
        lun = {"uuid": _uuid(), "name": path, "serial_number": serial or f"SER{next(self._serial)}",
               "location": {"volume": {"name": vol}}}
        self.luns_[path] = lun
        return lun

    def add_snapshot(self, vol, name, create_time, lock=None, comment="", cg=None):
        snap = {"uuid": _uuid(), "name": name, "create_time": create_time, "comment": comment}
        if lock is not None:
            snap["snaplock_expiry_time"] = lock
        if cg is not None:
            snap["cg"] = cg
        self.snaps[self.vols[vol]["uuid"]].append(snap)
        return snap

    def _locked(self, snap):
        from drs_fsxn import logic
        return not logic.may_delete(snap, self.lock_now())

    def set_snapshot_expiry(self, volume_uuid, snapshot_uuid, expiry_iso):
        from drs_fsxn import logic
        snap = next(s for s in self.snaps[volume_uuid] if s["uuid"] == snapshot_uuid)
        cur = snap.get("snaplock_expiry_time")
        if cur and logic.parse_iso(cur) > logic.parse_iso(expiry_iso):
            raise ValueError("refusing to shorten a lock")
        self.calls.append(("set_snapshot_expiry", volume_uuid, snap["name"], expiry_iso))
        snap["snaplock_expiry_time"] = expiry_iso

    # snapshot policies (#180)
    def snapshot_policy(self, svm, name):
        return self.policies.get(name)

    def create_snapshot_policy(self, svm, name, copies):
        self.calls.append(("create_snapshot_policy", name))
        for c in copies:
            c["schedule"].setdefault("uuid", _uuid())
        self.policies[name] = {"uuid": _uuid(), "name": name, "enabled": True, "copies": [dict(c) for c in copies]}

    def _policy(self, uuid):
        return next(p for p in self.policies.values() if p["uuid"] == uuid)

    def restore_file(self, svm, volume, snapshot, path):
        if not any(s["name"] == snapshot for s in self.snaps[self.vols[volume]["uuid"]]):
            raise RuntimeError(f"snapshot {snapshot} not found on {volume}")
        self.calls.append(("restore_file", volume, snapshot, path))
        if self.restore_leaves_offline:
            self.luns_[f"/vol/{volume}{path}"]["enabled"] = False

    def set_lun_offline(self, lun_uuid):
        lun = next(l for l in self.luns_.values() if l["uuid"] == lun_uuid)
        self.calls.append(("set_lun_offline", lun["name"]))
        lun["enabled"] = False

    def set_lun_online(self, lun_uuid):
        lun = next(l for l in self.luns_.values() if l["uuid"] == lun_uuid)
        self.calls.append(("set_lun_online", lun["name"]))
        lun["enabled"] = True

    def enable_snapshot_policy(self, policy_uuid):
        self.calls.append(("enable_snapshot_policy", policy_uuid))
        self._policy(policy_uuid)["enabled"] = True

    def add_policy_schedule(self, policy_uuid, copy):
        self.calls.append(("add_policy_schedule", copy["schedule"]["name"]))
        copy["schedule"].setdefault("uuid", _uuid())
        self._policy(policy_uuid)["copies"].append(dict(copy))

    def patch_policy_schedule(self, policy_uuid, schedule_uuid, body):
        self.calls.append(("patch_policy_schedule", schedule_uuid, tuple(sorted(body.items()))))
        c = next(c for c in self._policy(policy_uuid)["copies"] if c["schedule"]["uuid"] == schedule_uuid)
        c.update(body)

    def set_volume_snapshot_policy(self, volume_uuid, policy, enable_locking=True):
        name = next(n for n, v in self.vols.items() if v["uuid"] == volume_uuid)
        if enable_locking and any(name in c["volumes"] for c in self.cgs.values()):
            raise OntapError(f'ONTAP job failed: Volume "{name}" is part of a Consistency Group. Snapshot locking '
                             "cannot be enabled on a volume that is part of a Consistency Group. (code 918636)")
        self.calls.append(("set_volume_snapshot_policy", name, policy))
        if name in self.policy_patch_error:
            raise self.policy_patch_error[name]
        if name in self.policy_patch_ignored:
            return
        self.vols[name]["snapshot_policy"] = {"name": policy}
        if enable_locking and not self.ignore_locking:
            self.vols[name]["snapshot_locking_enabled"] = True

    def disable_snapshot_locking(self, volume_uuid):
        name = next(n for n, v in self.vols.items() if v["uuid"] == volume_uuid)
        if self.refuse_unlock or any(self._locked(sn) for sn in self.snaps.get(volume_uuid, [])):
            raise OntapError(f'ONTAP job failed: Unable to set volume attribute "snapshot-locking-enabled" for volume '
                             f'"{name}". Reason: the volume has unexpired locked snapshots. (code 524849)')
        self.calls.append(("disable_snapshot_locking", name))
        self.vols[name]["snapshot_locking_enabled"] = False

    def set_cg_snapshot_policy(self, cg_uuid, policy):
        cg = next(c for c in self.cgs.values() if c["uuid"] == cg_uuid)
        self.calls.append(("set_cg_snapshot_policy", cg["name"], policy))
        cg["snapshot_policy"] = {"name": policy}

    # volumes
    # Like OntapClient: a lookup returns only the fields asked for (its defaults when none are given), so code that
    # reads a field it did not ask for fails here as it would on ONTAP (#222).
    VOLUME_DEFAULT_FIELDS = "uuid,name,comment,clone,state,space"
    VOLUMES_DEFAULT_FIELDS = "uuid,name,comment,clone,state"

    @staticmethod
    def _only(record, fields):
        keep = {f.split(".")[0] for f in fields.split(",")} | {"uuid", "name"}
        return {k: v for k, v in record.items() if k in keep}

    def volume(self, svm, name, fields=None):
        v = self.vols.get(name)
        if v is None:
            return None
        cg = next((c["name"] for c in self.cgs.values() if name in c["volumes"]), None)
        v = v if cg is None else {**v, "consistency_group": {"name": cg}}
        return self._only(v, fields or self.VOLUME_DEFAULT_FIELDS)

    def volumes(self, svm, name_glob, fields=None):
        prefix = "" if name_glob == "*" else name_glob.rstrip("*")
        return [self._only(v, fields or self.VOLUMES_DEFAULT_FIELDS)
                for n, v in self.vols.items() if n.startswith(prefix)]

    def snapshots(self, volume_uuid, name_glob="*"):
        s = self.snaps.get(volume_uuid, [])
        if name_glob == "*":
            return list(s)
        if name_glob.endswith("*"):
            return [x for x in s if x["name"].startswith(name_glob[:-1])]
        return [x for x in s if x["name"] == name_glob]

    def run_ladder_schedule(self, lock_until):
        """What ONTAP's schedule does (#222): every volume on the ladder policy with locking on takes a locked
        snapshot. A drill clone that kept its parent's ladder then holds a lock that blocks its teardown."""
        from drs_fsxn import logic
        for name, v in self.vols.items():
            if logic.dig(v, "snapshot_policy", "name") == logic.LADDER_POLICY and v.get("snapshot_locking_enabled"):
                self.add_snapshot(name, f"{logic.LADDER_PREFIX}hourly.scheduled", self.lock_now().strftime(
                    "%Y-%m-%dT%H:%M:%SZ"), lock=lock_until)

    def create_snapshot(self, volume_uuid, name, comment=""):
        self.calls.append(("create_snapshot", volume_uuid, name))
        # Created now on the test clock, as ONTAP would (#202 review: a far-future time hid the stall check).
        self.snaps[volume_uuid].append({"uuid": _uuid(), "name": name, "create_time": self.lock_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
                                        "comment": comment})

    def purge_recovery_queue(self, svm, volume_glob):
        hit = [q for q in self.recovery_queue if q.startswith(volume_glob.rstrip("*"))]
        self.recovery_queue = [q for q in self.recovery_queue if q not in hit]
        self.calls.append(("purge_recovery_queue", volume_glob))
        return bool(hit)

    def _assert_not_held_by_queue(self, snap_name):
        if any(q.startswith(f"{snap_name}_") for q in self.recovery_queue):
            raise RuntimeError("snapshot locked: owners volume_clone (clone in recovery queue)")

    def delete_snapshot(self, volume_uuid, snapshot_uuid):
        snap = next(s for s in self.snaps[volume_uuid] if s["uuid"] == snapshot_uuid)
        self._assert_not_held_by_queue(snap["name"])
        if self._locked(snap):
            raise RuntimeError("snapshot is locked (snapshot locking)")
        if snap.get("cg"):
            raise RuntimeError("snapshot has not expired or is locked (code 1638555)")  # real ONTAP behaviour
        self.calls.append(("delete_snapshot", volume_uuid, snapshot_uuid))
        self.snaps[volume_uuid] = [s for s in self.snaps[volume_uuid] if s["uuid"] != snapshot_uuid]

    def create_flexclone(self, svm, clone_name, parent_volume, parent_snapshot, comment):
        self.calls.append(("create_flexclone", clone_name, parent_volume, parent_snapshot))
        clone = self.add_volume(clone_name, comment, True, parent_volume)
        clone["clone"]["parent_snapshot"] = {"name": parent_snapshot}
        parent = self.vols[parent_volume]  # #201, lab run 9: ONTAP copies these to the clone
        for key in ("snapshot_policy", "snapshot_locking_enabled"):
            if key in parent:
                clone[key] = parent[key]
        for path in [p for p in self.luns_ if p.startswith(f"/vol/{parent_volume}/")]:
            self.add_lun(path.replace(f"/vol/{parent_volume}/", f"/vol/{clone_name}/"))

    def set_volume_state(self, volume_uuid, state):
        name = next(n for n, v in self.vols.items() if v["uuid"] == volume_uuid)
        self.calls.append(("set_volume_state", name, state))
        self.vols[name]["state"] = state

    def set_volume_qos(self, volume_uuid, qos_policy):
        name = next(n for n, v in self.vols.items() if v["uuid"] == volume_uuid)
        if not self.vols[name]["clone"]["is_flexclone"]:
            raise AssertionError(f"QoS applied to non-clone volume {name}")
        self.calls.append(("set_volume_qos", name, qos_policy))

    def delete_volume(self, volume_uuid):
        name = next(n for n, v in self.vols.items() if v["uuid"] == volume_uuid)
        self.vols[name]["state"] = "offline"
        if any(self._locked(sn) for sn in self.snaps.get(volume_uuid, [])) or (
                name in self.refuse_delete_while_locking and self.vols[name].get("snapshot_locking_enabled")):
            raise OntapError(f'ONTAP job failed: Failed to delete volume "{name}". The volume has one or more '
                             "unexpired locked snapshots. (code 525058)")
        self.calls.append(("delete_volume", name))
        self.recovery_queue.append(f"{name}_{next(_ids)}")
        del self.vols[name]
        for p in [p for p in self.luns_ if p.startswith(f"/vol/{name}/")]:
            del self.luns_[p]

    # cg / qos
    def create_cg(self, svm, name, volumes):
        """Member snapshots added with cg="ladder-cg" (taken by the CG's policy) become this CG's snapshots."""
        snaps = []
        volumes_here = [v for v in volumes if v in self.vols]
        for n in sorted({sn["name"] for v in volumes_here for sn in self.snaps[self.vols[v]["uuid"]]
                         if sn.get("cg") == "ladder-cg"}):
            cg_snap = _uuid()
            snaps.append({"uuid": cg_snap, "name": n, "comment": ""})
            for v in volumes_here:
                for sn in self.snaps[self.vols[v]["uuid"]]:
                    if sn["name"] == n and sn.get("cg") == "ladder-cg":
                        sn["cg"] = cg_snap
        self.cgs[name] = {"uuid": _uuid(), "name": name, "volumes": volumes, "snaps": snaps}

    def cg(self, svm, name):
        return self.cgs.get(name)

    def create_cg_snapshot(self, cg_uuid, name, comment=""):
        cg = next(c for c in self.cgs.values() if c["uuid"] == cg_uuid)
        self.calls.append(("create_cg_snapshot", cg["name"], name))
        cg_snap = _uuid()
        cg.setdefault("snaps", []).append({"uuid": cg_snap, "name": name, "comment": comment})
        for v in cg["volumes"]:
            self.snaps[self.vols[v]["uuid"]].append({"uuid": _uuid(), "name": name, "create_time": "2026-11-14T00:00:00Z",
                                                     "comment": comment, "cg": cg_snap})

    def list_cgs(self, svm):
        return list(self.cgs.values())

    def cgs_for_volume(self, svm, volume_name):
        return [c for c in self.cgs.values() if volume_name in c["volumes"]]

    def cg_snapshots(self, cg_uuid, name_glob="*"):
        cg = next(c for c in self.cgs.values() if c["uuid"] == cg_uuid)
        return [s for s in cg.get("snaps", []) if name_glob in ("*", s["name"])]

    def delete_cg_snapshot(self, cg_uuid, snapshot_uuid):
        cg = next(c for c in self.cgs.values() if c["uuid"] == cg_uuid)
        self._assert_not_held_by_queue(next(s["name"] for s in cg["snaps"] if s["uuid"] == snapshot_uuid))
        if any(self._locked(sn) for v in cg["volumes"] for sn in self.snaps[self.vols[v]["uuid"]]
               if sn.get("cg") == snapshot_uuid):
            raise RuntimeError("a copy of the consistency-group snapshot is locked")
        self.calls.append(("delete_cg_snapshot", cg["name"], snapshot_uuid))
        cg["snaps"] = [s for s in cg.get("snaps", []) if s["uuid"] != snapshot_uuid]
        for v in cg["volumes"]:
            u = self.vols[v]["uuid"]
            self.snaps[u] = [s for s in self.snaps[u] if s.get("cg") != snapshot_uuid]

    def ensure_qos_policy(self, svm, name, max_iops, max_mbps):
        # #248: the real client returns the name it ensured; qos_name_for_svm lets a test give an SVM its own name
        name = getattr(self, "qos_name_for_svm", {}).get(svm, name)
        self.qos.add(name)
        return name

    # san
    def luns(self, svm, **f):
        out = list(self.luns_.values())
        if "name" in f:  # ONTAP query: "a|b" matches either name
            names = set(f["name"].split("|"))
            out = [l for l in out if l["name"] in names]
        if "location.volume.name" in f:
            out = [l for l in out if l["location"]["volume"]["name"] == f["location.volume.name"]]
        return out

    def luns_for_iqn(self, svm, iqn):
        from drs_fsxn.ontap import OntapClient
        return OntapClient.luns_for_iqn(self, svm, iqn)

    def iscsi_lifs(self, svm):
        return ["10.0.1.10", "10.0.2.10"]

    def create_lun(self, svm, path, size_bytes, os_type="windows_2008"):
        self.add_lun(path)

    def igroup(self, svm, name):
        return self.igroups.get(name)

    def igroups_with_initiator(self, svm, iqn):
        return [g for g in self.igroups.values() if any(i["name"] == iqn for i in g["initiators"])]

    def create_igroup(self, svm, name, initiators, os_type="windows"):
        self.calls.append(("create_igroup", name, tuple(initiators)))
        self.igroups[name] = {"uuid": _uuid(), "name": name, "initiators": [{"name": i} for i in initiators]}

    def _ig_by_uuid(self, u):
        return next(g for g in self.igroups.values() if g["uuid"] == u)

    def add_igroup_initiator(self, igroup_uuid, iqn):
        self.calls.append(("add_initiator", self._ig_by_uuid(igroup_uuid)["name"], iqn))
        self._ig_by_uuid(igroup_uuid)["initiators"].append({"name": iqn})

    def remove_igroup_initiator(self, igroup_uuid, iqn):
        g = self._ig_by_uuid(igroup_uuid)
        self.calls.append(("remove_initiator", g["name"], iqn))
        g["initiators"] = [i for i in g["initiators"] if i["name"] != iqn]

    def delete_igroup(self, igroup_uuid):
        g = self._ig_by_uuid(igroup_uuid)
        self.calls.append(("delete_igroup", g["name"]))
        del self.igroups[g["name"]]

    def lun_maps(self, svm, **f):
        out = self.maps
        if "lun.name" in f:
            out = [m for m in out if m["lun"]["name"] == f["lun.name"]]
        if "lun.uuid" in f:
            out = [m for m in out if m["lun"]["uuid"] == f["lun.uuid"]]
        if "igroup.name" in f:
            out = [m for m in out if m["igroup"]["name"] == f["igroup.name"]]
        return list(out)

    def map_lun(self, svm, lun_path, igroup_name, lun_id=None):
        self.calls.append(("map_lun", lun_path, igroup_name))
        lun, ig = self.luns_[lun_path], self.igroups[igroup_name]
        self.maps.append({"lun": {"name": lun_path, "uuid": lun["uuid"]},
                          "igroup": {"name": igroup_name, "uuid": ig["uuid"]}, "logical_unit_number": lun_id})

    def unmap_lun(self, lun_uuid, igroup_uuid):
        self.calls.append(("unmap_lun", lun_uuid))
        self.maps = [m for m in self.maps if not (m["lun"]["uuid"] == lun_uuid and m["igroup"]["uuid"] == igroup_uuid)]

    def iscsi_sessions(self, svm):
        return list(self.sessions)

    # private CLI view of sessions (#152): rows with initiator_name, tpgroup, tsih
    def iscsi_cli_sessions(self, svm, iqn):
        self.calls.append(("cli_sessions", iqn))
        if self.cli_sessions_error:
            raise self.cli_sessions_error
        return [r for r in self.cli_sessions if r["initiator_name"] == iqn]

    def shutdown_iscsi_session(self, svm, tpgroup, tsih):
        self.calls.append(("shutdown_session", tpgroup, tsih))
        gone = [r for r in self.cli_sessions if (r["tpgroup"], r["tsih"]) == (tpgroup, tsih)]
        self.cli_sessions = [r for r in self.cli_sessions if (r["tpgroup"], r["tsih"]) != (tpgroup, tsih)]
        if self.relogin_after_shutdown:  # a live initiator logs straight back in (#151 T6)
            self.cli_sessions.append({"initiator_name": self.relogin_after_shutdown, "tpgroup": tpgroup, "tsih": tsih + 100})
        # the REST view loses an initiator once its last session is shut down (#276 reads it back)
        for row in gone:
            iqn = row["initiator_name"]
            if not any(r["initiator_name"] == iqn for r in self.cli_sessions):
                self.sessions = [s for s in self.sessions if (s.get("initiator") or {}).get("name") != iqn]


class FakeAws:
    def __init__(self):
        self.ri = {}
        self.jobs = {}
        self.sources = {}
        self.params = {}
        self.states = {}
        self.ips = {}
        self.stopped = []
        self.sgs = {}
        self.executed_by = {}  # #316: automation execution id -> ExecutedBy ARN
        self.sg_all_interfaces = {}
        self.tags = {}
        self.notifications = []
        self.instances = {}
        self.automations = []

    def recovery_instance(self, iid):
        return self.ri.get(iid)

    def job(self, job_id):
        return self.jobs.get(job_id)

    def source_server(self, sid):
        return self.sources.get(sid)

    def instance_state(self, iid):
        return self.states.get(iid, "not-found")

    def instance_private_ips(self, iid):
        return self.ips.get(iid, [])

    def stop_instance(self, iid, force=True):
        self.stopped.append(iid)
        self.states[iid] = "stopping"

    def set_security_groups(self, iid, groups, all_interfaces=False):
        self.sgs[iid] = list(groups)
        self.sg_all_interfaces[iid] = all_interfaces

    def tag_instance(self, iid, tags):
        self.tags.setdefault(iid, {}).update(tags)

    def get_json_param(self, name):
        import json
        v = self.params.get(name)
        return json.loads(v) if v else None

    def put_param(self, name, value):
        self.params[name] = value

    def list_params(self, path):
        base = path.rstrip("/") + "/"
        return {k: v for k, v in self.params.items() if k.startswith(base) and "/" not in k[len(base):]}

    def delete_param(self, name):
        return self.params.pop(name, None) is not None

    def notify(self, topic, subject, message):
        self.notifications.append((subject, message))

    def instance(self, iid):
        return self.instances.get(iid)

    def automation_started_by(self, execution_id):
        if execution_id not in self.executed_by:
            raise RuntimeError(f"AutomationExecutionNotFound: {execution_id}")
        return self.executed_by[execution_id]

    def start_automation(self, document, parameters, client_token=None):
        # like SSM: a repeat with the same client token (and parameters) returns the first execution
        tokens = self.__dict__.setdefault("automation_tokens", {})
        if client_token and client_token in tokens:
            return tokens[client_token]
        self.automations.append((document, parameters))
        execution = f"exec-{len(self.automations)}"
        if client_token:
            tokens[client_token] = execution
        return execution
