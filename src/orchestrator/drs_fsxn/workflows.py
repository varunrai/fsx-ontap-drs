"""Drill / recovery / teardown workflows. Dependencies (ONTAP client, AWS adapter) are injected.

Safety model (see docs/validation/evidence.md):
  1. Every DRS-launched instance boots in an ISOLATED security group with no iSCSI egress.
  2. prepare      - decide mode (fail closed), build drill clones or fence + rotate the production IQN.
  3. guest        - set the unique IQN the orchestrator assigned (drill-<id> / <host>-<id>).
  4. open_network - only now allow iSCSI (drill: drill SG, recovery: production SG).
  5. guest        - log in, online disks, restart services.
  6. finalize     - verify no session uses an unexpected IQN, otherwise re-isolate (containment).
"""

import base64
import json
import os
import time
from dataclasses import dataclass, field

from . import logic
from .logic import DRILL, NOOP, RECOVERY, FailClosed


def _aws_error(exc):
    """(code, message) when exc is a botocore ClientError (duck-typed; botocore is not needed to import this
    module), else None. Only the AWS error code and message text are returned."""
    response = getattr(exc, "response", None)
    err = response.get("Error") if isinstance(response, dict) else None
    if not isinstance(err, dict):
        return None
    return str(err.get("Code", "Unknown")), str(err.get("Message", ""))


DRS_MANAGED_TAG, DRS_MANAGED_VALUE = "AWSElasticDisasterRecoveryManaged", "drs.amazonaws.com"
HOST_TAG = "drs-fsxn:host"


def _security_group_ids(instance):
    """Every security group id on the instance, from its interfaces and the instance itself."""
    ids = {g.get("GroupId") for n in instance.get("NetworkInterfaces") or [] for g in n.get("Groups") or []}
    ids |= {g.get("GroupId") for g in instance.get("SecurityGroups") or []}
    return sorted(i for i in ids if i)


def _as_bool(value):
    """Host-record and Automation values arrive as bool or as the string 'true'/'false'."""
    return str(value).lower() == "true"


def _ids(value):
    return [g for g in (value or "").split(",") if g]


@dataclass
class Config:
    svm: str
    param_prefix: str = "/drs-fsxn"
    qos_policy: str = ""
    qos_max_iops: int = 0
    qos_max_mbps: int = 0
    drill_ttl_hours: int = 72
    isolated_sg_ids: list = field(default_factory=list)
    drill_sg_ids: list = field(default_factory=list)
    recovery_sg_ids: list = field(default_factory=list)
    sns_topic: str = ""
    # #152: 0 = no wait. ONTAP keeps a stopped host's sessions for about 12 minutes (L-34, #151), so a wait for
    # them to clear always ran out; the forced initiator removal is the fence. Kept for operators who want it.
    fence_wait_seconds: int = 0
    poll_seconds: int = 10
    # #152: after the old IQN's sessions are shut down, look again this many seconds later (liveness check).
    session_recheck_seconds: int = 5
    # #150: Automation started for a DRS launch as soon as the instance runs (empty = early trigger off).
    early_trigger_document: str = ""

    @classmethod
    def from_env(cls, env=None):
        env = env if env is not None else os.environ

        def number(key, default):
            return int(env.get(key, str(default)) or default)  # an empty value means the default

        return cls(
            svm=env["SVM_NAME"],
            param_prefix=env.get("PARAM_PREFIX", "/drs-fsxn").rstrip("/"),
            qos_policy=env.get("QOS_POLICY_NAME", ""),
            qos_max_iops=number("QOS_MAX_IOPS", 0),
            qos_max_mbps=number("QOS_MAX_MBPS", 0),
            drill_ttl_hours=number("DRILL_TTL_HOURS", 72),
            isolated_sg_ids=_ids(env.get("ISOLATED_SECURITY_GROUP_IDS")),
            drill_sg_ids=_ids(env.get("DRILL_SECURITY_GROUP_IDS")),
            recovery_sg_ids=_ids(env.get("RECOVERY_SECURITY_GROUP_IDS")),
            sns_topic=env.get("SNS_TOPIC_ARN", ""),
            fence_wait_seconds=number("FENCE_WAIT_SECONDS", 0),
            session_recheck_seconds=number("SESSION_RECHECK_SECONDS", 5),
            early_trigger_document=env.get("EARLY_TRIGGER_DOCUMENT", ""),
        )

    def host_param(self, host):
        return f"{self.param_prefix}/host/{host}"

    def disk_report_param(self, instance_id):
        return f"{self.param_prefix}/disks/{instance_id}"


def normalize_host(name):
    return (name or "").split(".")[0].upper()


def encode_plan(plan):
    return base64.b64encode(json.dumps(plan, separators=(",", ":")).encode()).decode()


def _option(explicit, record, key, default):
    """Automation parameter 'default' (or None) defers to the host record."""
    if explicit in (None, "", "default"):
        return record.get(key, default)
    return explicit


class Orchestrator:
    def __init__(self, cfg, ontap, aws, sleep=time.sleep, clock=time.time):
        self.cfg, self.ontap, self.aws = cfg, ontap, aws
        self.sleep, self.clock = sleep, clock
        self.log = []

    def _note(self, msg):
        self.log.append(msg)
        print(msg)

    # ============================================================ detection
    def _detect(self, instance_id, mode_override="auto"):
        ri = self.aws.recovery_instance(instance_id)
        job = self.aws.job((ri or {}).get("jobID"))
        mode, reason = logic.decide_mode((ri or {}).get("isDrill"), (job or {}).get("initiatedBy"), mode_override)
        if mode != NOOP and ri is None:
            raise FailClosed(f"{instance_id} is not a DRS recovery instance")
        return mode, reason, ri

    def _host_of(self, ri):
        src = self.aws.source_server(ri["sourceServerID"]) or {}
        hints = (src.get("sourceProperties") or {}).get("identificationHints") or {}
        host = normalize_host(hints.get("hostname"))
        if not host:
            raise FailClosed(f"no hostname hint for source server {ri['sourceServerID']}")
        rec = self.aws.get_json_param(self.cfg.host_param(host))
        if not rec or not rec.get("iqn"):
            raise FailClosed(f"host {host} is not registered ({self.cfg.host_param(host)})")
        return host, rec, hints

    def _expected_iqn(self, mode, host, instance_id):
        return logic.drill_iqn(instance_id) if mode == DRILL else logic.recovery_iqn(host, instance_id)

    def _instance_sessions(self, instance_id, expected_iqn):
        """G-01 detective control, one ONTAP read: the instance's iSCSI sessions, FailClosed if any uses another
        IQN than the one assigned. With the isolated launch SG this should never trigger."""
        ips = self.aws.instance_private_ips(instance_id)
        sessions = logic.sessions_from_ips(self.ontap.iscsi_sessions(self.cfg.svm), ips)
        hits = logic.unexpected_sessions(sessions, ips, [expected_iqn])
        if hits:
            names = sorted({(h.get("initiator") or {}).get("name") for h in hits})
            raise FailClosed(f"G-01 VIOLATION: {instance_id} ({ips}) has iSCSI sessions as {names}, "
                             f"expected only {expected_iqn}")
        return sessions

    def _assert_no_unexpected_sessions(self, instance_id, expected_iqn):
        self._instance_sessions(instance_id, expected_iqn)

    # =============================================================== prepare
    def prepare(self, instance_id, mode_override="auto", allow_fence_stop=None, snapshot_selection=None):
        mode, reason, ri = self._detect(instance_id, mode_override)
        self._note(f"mode={mode} ({reason})")
        if mode == NOOP:
            return {"mode": NOOP, "reason": reason, "hostname": "", "planB64": "", "notes": self.log}
        host, rec, hints = self._host_of(ri)
        expected_iqn = self._expected_iqn(mode, host, instance_id)
        self._assert_no_unexpected_sessions(instance_id, expected_iqn)

        targets = self.ontap.iscsi_lifs(self.cfg.svm)
        if not targets:
            raise FailClosed(f"no iSCSI LIFs on SVM {self.cfg.svm}")
        ctx = {"instance_id": instance_id, "job_id": ri.get("jobID"), "host": host, "rec": rec,
               "ri": ri, "hints": hints, "targets": targets}
        if mode == DRILL:
            sel = _option(snapshot_selection, rec, "snapshotSelection", "latest")
            plan = self._prepare_drill(ctx, sel)
        else:
            fence = _as_bool(_option(allow_fence_stop, rec, "allowFenceStop", False))
            plan = self._prepare_recovery(ctx, fence)
        return {"mode": mode, "reason": reason, "hostname": host, "planB64": encode_plan(plan), "notes": self.log}

    def _plan(self, ctx, mode, iqn, disks, extra=None):
        rec = ctx["rec"]
        plan = {
            "schema": 2, "mode": mode, "instanceId": ctx["instance_id"], "hostname": ctx["host"],
            "iqn": iqn, "targets": ctx["targets"], "sessionsPerTarget": int(rec.get("sessionsPerTarget", 2)),
            # status page: the guest publishes its disk letters/usage here after attach
            "diskReportParam": self.cfg.disk_report_param(ctx["instance_id"]),
            "disks": disks, "services": rec.get("services", []), "volumes": rec.get("volumes", {}),
            "disableDnsRegistration": mode == DRILL,
            # #153: the source logs in from its FsxnBootLogin startup task, so the guest logs in without
            # persistence and, on a recovery, points the task at the new instance.
            "bootLogin": bool(rec.get("bootLogin")),
        }
        plan.update(extra or {})
        return plan

    def _prod_luns(self, *iqns):
        # Union over all IQNs: a retry after a partial multi-igroup rotation has LUNs under both.
        luns, seen = [], set()
        for iqn in iqns:
            for lun in self.ontap.luns_for_iqn(self.cfg.svm, iqn):
                key = (lun["name"], lun.get("igroup"))
                if logic.lun_volume(lun).startswith(logic.DRILL_PREFIX) or key in seen:
                    continue
                seen.add(key)
                luns.append(lun)
        if luns:
            return luns
        raise FailClosed(f"no production LUNs mapped to {list(iqns)}")

    # ----------------------------------------------------------------- drill
    def _prepare_drill(self, ctx, selection):
        iid, svm, rec = ctx["instance_id"], self.cfg.svm, ctx["rec"]
        tag, iqn = logic.drill_tag(iid), logic.drill_iqn(iid)
        luns = self._prod_luns(rec["iqn"])

        if self.cfg.qos_policy:
            self.ontap.ensure_qos_policy(svm, self.cfg.qos_policy, self.cfg.qos_max_iops, self.cfg.qos_max_mbps)
        volumes = sorted({logic.lun_volume(lun) for lun in luns})
        snap = self._drill_snapshot(ctx, volumes, selection)
        comment = logic.drill_comment(iid, ctx["job_id"], ctx["host"], self.cfg.drill_ttl_hours, self.clock())

        clones = {}
        for v in volumes:
            cname = logic.clone_name(iid, v)
            if not self.ontap.volume(svm, cname):
                self.ontap.create_flexclone(svm, cname, v, snap, comment)
                self._note(f"created FlexClone {cname} from {v}@{snap}")
            if self.cfg.qos_policy:
                self.ontap.set_volume_qos(self.ontap.volume(svm, cname)["uuid"], self.cfg.qos_policy)
            clones[v] = cname

        self._ensure_drill_igroup(tag, iqn)

        disks = []
        for lun in luns:
            v = logic.lun_volume(lun)
            cpath = logic.clone_lun_path(lun["name"], v, clones[v])
            clun = (self.ontap.luns(svm, name=cpath) or [None])[0]
            if not clun:
                raise FailClosed(f"clone LUN {cpath} not found")
            if not self.ontap.lun_maps(svm, **{"lun.name": cpath, "igroup.name": tag}):
                self.ontap.map_lun(svm, cpath, tag, lun.get("lunId"))
            disks.append({"serial": clun["serial_number"], "sourceSerial": lun["serial_number"], "lun": cpath})
            self._note(f"mapped {cpath} -> {tag}")

        self.aws.tag_instance(iid, {"drs-fsxn:mode": "drill", "drs-fsxn:host": ctx["host"]})
        return self._plan(ctx, DRILL, iqn, disks, {"snapshot": snap, "clones": sorted(clones.values())})

    def _ensure_drill_igroup(self, tag, iqn):
        svm = self.cfg.svm
        ig = self.ontap.igroup(svm, tag)
        if not ig:
            self.ontap.create_igroup(svm, tag, [iqn])
        elif self._members(ig) != {iqn}:
            raise FailClosed(f"drill igroup {tag} has unexpected initiators")
        others = [g["name"] for g in self.ontap.igroups_with_initiator(svm, iqn) if g["name"] != tag]
        if others:
            raise FailClosed(f"drill IQN {iqn} present in non-drill igroups {others}")

    def _drill_snapshot(self, ctx, volumes, selection):
        """Name of the snapshot every parent volume has for this drill: an existing one at the DRS point in time,
        else a drill snapshot (created here when missing)."""
        svm, iid, rec = self.cfg.svm, ctx["instance_id"], ctx["rec"]
        vol_objs = {v: self.ontap.volume(svm, v) for v in volumes}
        pit = ctx["ri"].get("pointInTimeSnapshotDateTime")
        if selection == "matchDrsPit" and pit:
            existing = self._snapshot_at_pit(rec, vol_objs, pit)
            if existing:
                return existing

        name = logic.drill_tag(iid)
        if all(self._has_snapshot(vol_objs[v], name) for v in volumes):
            return name
        if len(volumes) > 1:
            if rec.get("consistencyGroup"):
                return self._create_cg_snapshot(rec["consistencyGroup"], name)
            self._require_inconsistent_snapshots_allowed(rec, volumes)
        for v in volumes:
            if not self._has_snapshot(vol_objs[v], name):
                self.ontap.create_snapshot(vol_objs[v]["uuid"], name, logic.DRILL_MARKER)
        return name

    def _snapshot_at_pit(self, rec, vol_objs, pit):
        """G-12: newest existing snapshot at or before the DRS point in time, or None (a new one is created)."""
        if len(vol_objs) > 1 and not rec.get("allowInconsistentSnapshots"):
            # Scheduled snapshots of different volumes are not taken atomically (G-09).
            self._note("G-12: matchDrsPit ignored for multi-volume host; using a new CG snapshot")
            return None
        by_vol = {v: self.ontap.snapshots(o["uuid"]) for v, o in vol_objs.items()}
        name = logic.pick_snapshot_for_pit(by_vol, pit)
        if name:
            self._note(f"G-12: using existing snapshot {name} (<= DRS PIT {pit})")
        else:
            self._note(f"G-12: no snapshot <= DRS PIT {pit}; creating a new one")
        return name

    def _has_snapshot(self, volume, name):
        return any(s["name"] == name for s in self.ontap.snapshots(volume["uuid"], name))

    def _create_cg_snapshot(self, cg_name, name):
        cg = self.ontap.cg(self.cfg.svm, cg_name)
        if not cg:
            raise FailClosed(f"consistency group {cg_name} not found")
        self.ontap.create_cg_snapshot(cg["uuid"], name, logic.DRILL_MARKER)
        self._note(f"G-09: CG snapshot {cg_name}@{name}")
        return name

    def _require_inconsistent_snapshots_allowed(self, rec, volumes):
        if not rec.get("allowInconsistentSnapshots"):
            raise FailClosed(f"G-09: LUNs span volumes {volumes} but no consistencyGroup is configured")
        self._note("G-09: WARNING independent per-volume snapshots (not crash-consistent)")

    # -------------------------------------------------------------- recovery
    def _prepare_recovery(self, ctx, allow_fence_stop):
        iid, host, rec = ctx["instance_id"], ctx["host"], ctx["rec"]
        new_iqn = logic.recovery_iqn(host, iid)

        if rec.get("instanceId") == iid and rec.get("iqn") == new_iqn:
            self._note("recovery already prepared for this instance (retry)")
            luns = self._prod_luns(new_iqn)
        else:
            luns = self._rotate_iqn(ctx, new_iqn, allow_fence_stop)

        self.aws.tag_instance(iid, {"drs-fsxn:mode": "recovery", "drs-fsxn:host": host})
        disks = [{"serial": lun["serial_number"], "sourceSerial": lun["serial_number"], "lun": lun["name"]}
                 for lun in luns]
        return self._plan(ctx, RECOVERY, new_iqn, disks)

    def _rotate_iqn(self, ctx, new_iqn, allow_fence_stop):
        """Fence the old source, then swap the production IQN for new_iqn in every igroup. Returns the LUNs."""
        iid, host, rec = ctx["instance_id"], ctx["host"], ctx["rec"]
        old_iqn = rec["iqn"]
        old_instance = rec.get("instanceId") or ctx["hints"].get("awsInstanceID")
        if old_instance == iid:
            raise FailClosed("host record points to this instance with a different IQN")
        luns = self._prod_luns(old_iqn, new_iqn)
        names = sorted({lun["igroup"] for lun in luns})
        for name in names:  # I-5: one host per IQN, no shared igroups; checked before any change
            self._assert_only_our_initiators(name, self._igroup_members(name), old_iqn, new_iqn,
                                             "; nothing was changed")
        self._fence_old_source(old_instance, old_iqn, allow_fence_stop)
        for name in names:
            self._rotate_igroup(name, old_iqn, new_iqn)
        for name in names:
            final = self._igroup_members(name)
            if final != {new_iqn}:
                raise FailClosed(f"igroup {name} initiators after rotation are {sorted(final)}, "
                                 f"expected only {new_iqn}")
        self.aws.put_param(self.cfg.host_param(host), json.dumps(
            {**rec, "iqn": new_iqn, "instanceId": iid, "previousInstanceId": old_instance,
             "previousIqn": old_iqn, "recoveredAt": int(self.clock())}))
        self._clear_old_sessions(host, old_instance, old_iqn)
        return luns

    def _igroup_members(self, name):
        return self._members(self.ontap.igroup(self.cfg.svm, name))

    @staticmethod
    def _members(igroup):
        return {i["name"] for i in (igroup or {}).get("initiators", [])}

    @staticmethod
    def _assert_only_our_initiators(name, members, old_iqn, new_iqn, suffix=""):
        extra = members - {old_iqn, new_iqn}
        if extra:
            raise FailClosed(f"igroup {name} holds unexpected initiator(s) {sorted(extra)}; "
                             f"refusing to rotate (possible concurrent recovery){suffix}")

    def _rotate_igroup(self, name, old_iqn, new_iqn):
        g = self.ontap.igroup(self.cfg.svm, name)
        if not g:
            raise FailClosed(f"igroup {name} disappeared during rotation")
        members = self._members(g)
        # Checked again right before the change: it can differ from the check made before the fence.
        self._assert_only_our_initiators(name, members, old_iqn, new_iqn)
        if new_iqn not in members:
            self.ontap.add_igroup_initiator(g["uuid"], new_iqn)
            # No atomic compare-and-set in ONTAP REST: re-read after our add. A foreign initiator
            # now means a concurrent recovery. Undo our add, keep the old IQN, fail closed (#52b).
            now = self._igroup_members(name)
            if now - {old_iqn, new_iqn}:
                self.ontap.remove_igroup_initiator(g["uuid"], new_iqn)
                raise FailClosed(f"igroup {name} gained initiator(s) {sorted(now - {old_iqn, new_iqn})} "
                                 "during rotation (concurrent recovery); rolled back, old IQN kept")
        if old_iqn in members:
            self.ontap.remove_igroup_initiator(g["uuid"], old_iqn)
        self._note(f"G-02/G-23: igroup {name} initiator {old_iqn} -> {new_iqn}")

    def _fence_aws(self, operation, instance, fn, *args, **kwargs):
        """Run an AWS call that the fencing decision depends on; an AWS API error fails closed."""
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            err = _aws_error(e)
            if err is None:
                raise
            code, message = err
            raise FailClosed(
                f"fence: {operation} on old source {instance} failed ({code}: {message}); nothing was changed. "
                "The old source needs the drs-fsxn:host tag and the orchestrator Lambda role must allow "
                "ec2:StopInstances on it") from e

    def _fence_old_source(self, old_instance, old_iqn, allow_fence_stop):
        sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        state = self._fence_aws("DescribeInstances", old_instance, self.aws.instance_state, old_instance) \
            if old_instance else "unknown"
        self._note(f"fence: old={old_instance} state={state} sessions={len(sessions)}")
        if not sessions:
            # IQN rotation is the fence; the old host has no LUN access when it returns (G-23).
            return
        if state in logic.STOPPED_STATES:
            # ONTAP keeps sessions of a stopped host for minutes (lab finding L-22); they cannot carry
            # I/O, and the IQN rotation below removes their LUN access anyway.
            self._note(f"fence: {len(sessions)} stale session(s) from {state} instance; rotating IQN")
            return
        if not allow_fence_stop:
            raise FailClosed(f"old source {old_instance} still has {len(sessions)} iSCSI session(s); "
                             "set allowFenceStop=true (host record or automation parameter) to stop it")
        if old_instance and state != "stopping":  # the stopped states returned above
            self._fence_aws("StopInstances", old_instance, self.aws.stop_instance, old_instance, force=True)
            self._note(f"fence: stop requested for {old_instance}")
        # #152: no wait by default. The forced initiator removal in the rotation is the fence; the old sessions
        # are shut down after it (_clear_old_sessions).
        deadline = self.clock() + self.cfg.fence_wait_seconds
        while sessions and self.clock() < deadline:
            self.sleep(self.cfg.poll_seconds)
            sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        if sessions:
            self._note("fence: sessions still present; forced initiator removal cuts LUN access")

    def _clear_old_sessions(self, host, old_instance, old_iqn):
        """#152: after the fence, shut down every session of the old IQN, then look once more.

        Cleanup and a liveness signal, never the fence (a live initiator logs back in within a second, #151 T6):
        no sessions afterwards means ONTAP's list is accurate at once instead of after about 12 minutes; sessions
        that come back mean the old server is still running. It has no LUN access, so the recovery continues and
        an alert goes out. Any error here is logged and ignored: the forced removal already fenced the old IQN.
        """
        svm = self.cfg.svm
        try:
            found = self.ontap.iscsi_cli_sessions(svm, old_iqn)
            if not found:
                self._note(f"fence: no sessions of {old_iqn} left")
                return
            for s in found:
                self.ontap.shutdown_iscsi_session(svm, s["tpgroup"], s["tsih"])
            self._note(f"fence: shut down {len(found)} session(s) of {old_iqn}")
            self.sleep(self.cfg.session_recheck_seconds)
            back = self.ontap.iscsi_cli_sessions(svm, old_iqn)
        except Exception as e:  # noqa: BLE001 - cleanup only; the fence is already in place
            self._note(f"fence: session cleanup for {old_iqn} skipped ({type(e).__name__}: {e})")
            return
        if not back:
            self._note(f"fence: sessions of {old_iqn} cleared")
            return
        # A forced stop takes longer than the recheck (#160): an old server that is stopping or stopped logs back in
        # for a few seconds and its sessions end with it. Alert only when it is not on its way down. A lookup error
        # keeps the alert.
        try:
            state = self.aws.instance_state(old_instance) if old_instance else "unknown"
        except Exception:  # noqa: BLE001
            state = "unknown"
        if state in logic.GOING_DOWN_STATES:
            self._note(f"fence: old server {old_instance} is {state}; its {len(back)} session(s) end with it")
            return
        msg = (f"Old server {old_instance or 'unknown'} of {host} logged in again as {old_iqn} "
               f"({len(back)} session(s)) after the recovery fenced it. It has no LUN access; stop it.")
        self._note(f"fence: ALERT {msg}")
        self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN {host}: old server still running", msg)

    # ========================================================= early trigger
    def early_trigger(self, instance_id):
        """#150: an instance entered `running`. If it is a DRS launch of a protected host, start the attach now
        instead of waiting about 6 minutes for DRS's post-launch action, which stays as the fallback.

        Only starts an Automation; it changes nothing on the instance, ONTAP or the host record. The Automation waits
        for DRS to register the instance and for its SSM agent, then runs the same PostLaunchTrigger document, whose
        isolated-SG guard and per-instance marker make the later DRS run wait for this one instead of repeating it.
        """
        doc = self.cfg.early_trigger_document
        if not doc:
            return {"instanceId": instance_id, "started": False, "reason": "early trigger disabled"}
        inst = self.aws.instance(instance_id)
        if not inst:
            return {"instanceId": instance_id, "started": False, "reason": "instance not found"}
        groups = _security_group_ids(inst)
        if not groups or not self.cfg.isolated_sg_ids or set(groups) != set(self.cfg.isolated_sg_ids):
            return {"instanceId": instance_id, "started": False, "reason": "not in the isolated security group only"}
        tags = {t.get("Key"): t.get("Value") for t in inst.get("Tags", []) or []}
        if tags.get(DRS_MANAGED_TAG) != DRS_MANAGED_VALUE and not tags.get(HOST_TAG):
            return {"instanceId": instance_id, "started": False, "reason": "not a DRS launch of a protected host"}
        execution = self.aws.start_automation(doc, {"InstanceId": [instance_id]})
        self._note(f"#150: early trigger {execution} started for {instance_id}")
        return {"instanceId": instance_id, "started": True, "executionId": execution}

    # ========================================================== open network
    def open_network(self, instance_id, mode_override="auto"):
        """Allow iSCSI only after prepare + guest IQN change. Mode is re-derived, never trusted from input."""
        mode, _, ri = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        host, rec, _ = self._host_of(ri)
        if mode == DRILL:
            if not self.ontap.igroup(self.cfg.svm, logic.drill_tag(instance_id)):
                raise FailClosed("drill not prepared for this instance")
            groups = self.cfg.drill_sg_ids
        else:
            if rec.get("instanceId") != instance_id:
                raise FailClosed("recovery not prepared for this instance")
            groups = self.cfg.recovery_sg_ids
        if not groups:
            raise FailClosed(f"no security groups configured for {mode}")
        self.aws.set_security_groups(instance_id, groups)
        self._note(f"G-01/G-11: {mode} network opened with {groups}")
        return {"mode": mode, "securityGroups": groups}

    # ======================================================== verify / contain
    def _isolate(self, instance_id, reason):
        if self.cfg.isolated_sg_ids:
            self.aws.set_security_groups(instance_id, self.cfg.isolated_sg_ids)
        self._note(f"CONTAINED {instance_id}: {reason}")

    def verify_sessions(self, instance_id, mode_override="auto"):
        """Gate between guest login and disk attach (L-17): only the assigned IQN may be logged in."""
        mode, _, ri = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        host, _, _ = self._host_of(ri)
        expected = self._expected_iqn(mode, host, instance_id)
        try:
            ok = self._instance_sessions(instance_id, expected)
        except FailClosed as e:
            self._isolate(instance_id, str(e))
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN CONTAINED {instance_id}", str(e))
            raise
        if not ok:
            raise FailClosed(f"{instance_id} has no iSCSI session as {expected}")
        return {"mode": mode, "sessions": len(ok), "iqn": expected}

    def _contain_after_failure(self, instance_id):
        """Failure path: never leave a failed drill with iSCSI access; check recoveries for wrong IQNs.

        Only DRS recovery instances are ever isolated (B-22): an Automation started by mistake for any
        other instance, e.g. a production server, must not swap that instance's security groups.
        """
        try:
            known = self.aws.recovery_instance(instance_id) is not None
        except Exception:  # DRS unavailable: still treat as possibly ours and classify below
            known = True
        if not known:
            return "none: not a DRS recovery instance (left untouched)"
        try:
            mode, _, ri = self._detect(instance_id)
        except Exception as e:  # cannot classify -> isolate (fail closed)
            self._isolate(instance_id, f"mode unknown after failure: {e}")
            return "isolated (mode unknown)"
        if mode == DRILL:
            self._isolate(instance_id, "drill failed")
            return "isolated (drill)"
        if mode == RECOVERY:
            host, _, _ = self._host_of(ri)
            try:
                self._assert_no_unexpected_sessions(instance_id, self._expected_iqn(mode, host, instance_id))
            except FailClosed as e:
                self._isolate(instance_id, str(e))
                return "isolated (unexpected sessions)"
        return "no containment needed"

    # ============================================================== finalize
    def finalize(self, instance_id, mode, hostname, status="Success", detail=""):
        """Containment: any session with an unexpected IQN re-isolates the instance."""
        if status != "Success":
            detail = f"{detail}; containment: {self._contain_after_failure(instance_id)}"
        elif mode in (DRILL, RECOVERY):
            try:
                self._assert_no_unexpected_sessions(instance_id, self._expected_iqn(mode, hostname, instance_id))
            except FailClosed as e:
                self._isolate(instance_id, str(e))
                status, detail = "Contained", f"{e}; instance re-isolated"
        subject = f"DRS-FSxN {mode} {status}: {hostname} {instance_id}"
        self.aws.notify(self.cfg.sns_topic, subject, json.dumps(
            {"instanceId": instance_id, "mode": mode, "host": hostname, "status": status, "detail": detail}))
        if status == "Contained":
            raise FailClosed(detail)
        return {"status": status}

    # ============================================================== teardown
    def teardown(self, instance_id):
        svm, tag = self.cfg.svm, logic.drill_tag(instance_id)
        removed = []
        if self.aws.delete_param(self.cfg.disk_report_param(instance_id)):
            removed.append("disk-report")
        clones = self.ontap.volumes(svm, f"{tag}_*")
        ig = self.ontap.igroup(svm, tag)
        if not clones and not ig:
            return {"instanceId": instance_id, "removed": removed}
        if ig:
            logic.assert_drill_owned_name(ig["name"], instance_id)
        for vol in clones:
            logic.assert_drill_owned_volume(vol, instance_id)

        for vol in clones:
            self._unmap_clone_luns(vol, tag)
        if ig:
            self.ontap.delete_igroup(ig["uuid"])
            removed.append(f"igroup:{tag}")
        parents = set()
        for vol in clones:
            parents.add(((vol.get("clone") or {}).get("parent_volume") or {}).get("name"))
            self.ontap.delete_volume(vol["uuid"])
            removed.append(f"volume:{vol['name']}")
        removed += self._delete_drill_snapshots(tag, sorted(filter(None, parents)))
        self._note(f"teardown {instance_id}: {removed}")
        return {"instanceId": instance_id, "removed": removed}

    def _unmap_clone_luns(self, vol, tag):
        """Unmap every LUN of a drill clone; a map to any igroup but the drill's own stops the teardown."""
        svm = self.cfg.svm
        for lun in self.ontap.luns(svm, **{"location.volume.name": vol["name"]}):
            for mp in self.ontap.lun_maps(svm, **{"lun.name": lun["name"]}):
                if mp["igroup"]["name"] != tag:
                    raise logic.SafetyError(f"clone LUN {lun['name']} mapped to foreign igroup")
                self.ontap.unmap_lun(mp["lun"]["uuid"], mp["igroup"]["uuid"])

    def _delete_drill_snapshots(self, tag, parent_volumes):
        """Delete snapshot `tag` (ours only) from the parents; CG-owned snapshots via the CG API."""
        svm, removed = self.cfg.svm, []
        if self.ontap.purge_recovery_queue(svm, f"{tag}_*"):
            removed.append(f"recovery-queue:{tag}_*")
        for p in parent_volumes:
            for cg in self.ontap.cgs_for_volume(svm, p):
                for s in self.ontap.cg_snapshots(cg["uuid"], tag):
                    if s["name"] == tag and logic.DRILL_MARKER in (s.get("comment") or ""):
                        self.ontap.delete_cg_snapshot(cg["uuid"], s["uuid"])
                        removed.append(f"cg-snapshot:{cg['name']}@{tag}")
        for p in parent_volumes:
            pv = self.ontap.volume(svm, p)
            for s in self.ontap.snapshots(pv["uuid"], tag) if pv else []:
                if s["name"] == tag and logic.DRILL_MARKER in (s.get("comment") or ""):
                    self.ontap.delete_snapshot(pv["uuid"], s["uuid"])
                    removed.append(f"snapshot:{p}@{tag}")
        return removed

    def sweep(self):
        """Scheduled cleanup. One failing drill is recorded in report["errors"]; it never stops the others."""
        report = {"tornDown": [], "expiredRunning": [], "orphanSnapshots": [], "errors": []}
        seen = {}
        for vol in self.ontap.volumes(self.cfg.svm, f"{logic.DRILL_PREFIX}*"):
            meta = logic.parse_drill_comment(vol.get("comment"))
            if meta and "instance" in meta:
                seen.setdefault(meta["instance"], meta)
        for iid, meta in seen.items():
            self._sweep_step(report, iid, self._sweep_drill, iid, meta, report)
        # Orphaned drill snapshots (clones already gone, snapshot deletion failed earlier).
        for vol in self.ontap.volumes(self.cfg.svm, "*"):
            if not vol["name"].startswith(logic.DRILL_PREFIX):
                self._sweep_step(report, vol["name"], self._sweep_orphan_snapshots, vol, seen, report)
        if report["expiredRunning"] or report["errors"]:
            self.aws.notify(self.cfg.sns_topic, "DRS-FSxN: drill sweep needs attention", json.dumps(report))
        return report

    def _sweep_step(self, report, subject, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - keep sweeping; the failure is reported, not swallowed
            self._note(f"sweep: {subject} failed ({type(e).__name__}: {e})")
            report["errors"].append({"subject": subject, "error": f"{type(e).__name__}: {e}"})

    def _sweep_drill(self, iid, meta, report):
        state = self.aws.instance_state(iid)
        if state in logic.GONE_STATES:
            self.teardown(iid)
            report["tornDown"].append(iid)
        elif int(meta.get("expires", "0")) < self.clock():
            report["expiredRunning"].append(iid)

    def _sweep_orphan_snapshots(self, vol, seen, report):
        for s in self.ontap.snapshots(vol["uuid"], f"{logic.DRILL_PREFIX}*"):
            iid = logic.instance_id_from_tag(s["name"])
            if logic.DRILL_MARKER not in (s.get("comment") or "") or iid in seen:
                continue
            if self.ontap.volumes(self.cfg.svm, f"{s['name']}_*"):
                continue  # clones still exist; their teardown owns the snapshot
            if self.aws.instance_state(iid) in logic.GONE_STATES:
                report["orphanSnapshots"] += self._delete_drill_snapshots(s["name"], [vol["name"]])

    # ============================================================ onboarding
    REGISTRABLE_SETTINGS = {"consistencyGroup", "allowInconsistentSnapshots", "services", "volumes",
                            "allowFenceStop", "snapshotSelection", "sessionsPerTarget", "bootLogin"}

    def register_source(self, hostname, instance_id, iqn=None, settings=None):
        """Create/update the host record. Validates that the IQN really maps production LUNs."""
        host = normalize_host(hostname)
        logic.validate_instance_id(instance_id)
        unknown = set(settings or {}) - self.REGISTRABLE_SETTINGS
        if unknown:
            raise ValueError(f"unknown settings {sorted(unknown)}")
        if self.aws.instance_state(instance_id) in logic.GONE_STATES:
            raise FailClosed(f"{instance_id} does not exist")
        rec = self.aws.get_json_param(self.cfg.host_param(host)) or {}
        iqn = iqn or rec.get("iqn") or f"iqn.1991-05.com.microsoft:{host.lower()}"
        luns = self._prod_luns(iqn)
        vols = sorted({logic.lun_volume(lun) for lun in luns})
        merged = {**rec, **(settings or {}), "hostname": host, "iqn": iqn, "instanceId": instance_id}
        if len(vols) > 1 and not merged.get("consistencyGroup") and not merged.get("allowInconsistentSnapshots"):
            raise ValueError(f"LUNs span {vols}: set consistencyGroup (G-09)")
        self.aws.put_param(self.cfg.host_param(host), json.dumps(merged))
        return {"host": merged, "luns": [lun["name"] for lun in luns], "volumes": vols}

    # ============================================================ lab/inspect
    def lab_setup(self, iqn, igroup, luns, consistency_group=None):
        svm = self.cfg.svm
        if not self.ontap.igroup(svm, igroup):
            self.ontap.create_igroup(svm, igroup, [iqn])
        for spec in luns:
            path = f"/vol/{spec['volume']}/{spec['name']}"
            if not self.ontap.luns(svm, name=path):
                self.ontap.create_lun(svm, path, int(spec["sizeGb"]) * 1024 ** 3)
            if not self.ontap.lun_maps(svm, **{"lun.name": path, "igroup.name": igroup}):
                self.ontap.map_lun(svm, path, igroup, spec.get("lunId"))
        vols = sorted({s["volume"] for s in luns})
        if consistency_group and len(vols) > 1 and not self.ontap.cg(svm, consistency_group):
            self.ontap.create_cg(svm, consistency_group, vols)
        return {"igroup": igroup, "luns": [f"/vol/{s['volume']}/{s['name']}" for s in luns]}

    def lab_cleanup(self, consistency_group):
        """Lab only, before `terraform destroy`: a consistency group blocks FSx volume deletion."""
        cg = self.ontap.cg(self.cfg.svm, consistency_group)
        if cg:
            self.ontap.delete_cg(cg["uuid"])
        return {"deletedConsistencyGroup": bool(cg)}

    def inspect(self, instance_id=None):
        sessions = self.ontap.iscsi_sessions(self.cfg.svm)
        out = {"iscsiLifs": self.ontap.iscsi_lifs(self.cfg.svm), "sessions": [
            {"iqn": (s.get("initiator") or {}).get("name"),
             "ips": [(c.get("initiator_address") or {}).get("address") for c in s.get("connections", []) or []],
             "igroups": [g.get("name") for g in s.get("igroups", []) or []]}
            for s in sessions]}
        if instance_id:
            tag = logic.drill_tag(instance_id)
            out["drillVolumes"] = [v["name"] for v in self.ontap.volumes(self.cfg.svm, f"{tag}_*")]
            out["drillIgroup"] = bool(self.ontap.igroup(self.cfg.svm, tag))
            out["instanceIps"] = self.aws.instance_private_ips(instance_id)
        return out
