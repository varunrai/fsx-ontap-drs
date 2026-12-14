"""Shared state and helpers for the orchestrator workflows (detection, session guard, plan building)."""

import json
import time
from datetime import datetime, timezone

from . import logic
from .logic import DRILL, NOOP, FailClosed

from .config import normalize_host  # noqa: F401

# #244: the longest the guest waits for DRS's post-convert step before any iSCSI work (OPTIMAL: about 10 minutes).
POST_CONVERT_WAIT_SECONDS = 900


class OrchestratorBase:
    """Dependencies plus the helpers every workflow uses. Workflows are mixins on top of it."""


    def __init__(self, cfg, ontap, aws, sleep=time.sleep, clock=time.time):
        self.cfg, self.ontap, self.aws = cfg, ontap, aws
        self.sleep, self.clock = sleep, clock
        self.log = []

    def _now(self):
        """The orchestrator clock as an aware UTC datetime (lock rules compare datetimes)."""
        return datetime.fromtimestamp(self.clock(), timezone.utc)

    def _update_host_record(self, host, changes, drop=()):
        """Write only `changes` (and remove `drop`) on the freshest host record, read just before the write.

        SSM has no compare-and-set. Several writers (finalize, a recovery, register_source, restore_luns, the hourly
        ladder_check) each own a few keys; writing back a copy read seconds earlier would undo another writer's keys,
        such as an anomaly ladder_check set while a drill was finishing (review #195)."""
        fresh = self.aws.get_json_param(self.cfg.host_param(host)) or {}
        rec = {k: v for k, v in {**fresh, **changes}.items() if k not in drop}
        self.aws.put_param(self.cfg.host_param(host), json.dumps(rec))
        return rec

    def _note(self, msg):
        self.log.append(msg)
        print(msg)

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
        self._assert_own_record(host, rec)
        self._assert_same_server(host, rec, hints, ri["sourceServerID"])
        return host, rec, hints

    @staticmethod
    def _assert_same_server(host, record, hints, source_server_id):
        """#318: the host record is found by the short hostname only, so app01.dev and app01.prod would share one. The
        source server's EC2 instance must be the record's instance, the one before it, or the source a recovery
        recorded (sourceInstanceId): DRS keeps replicating the original source server after a recovery, so a second
        recovery, and every step after its rotation, launches from an instance two owners back (lab run 12). A source
        with no instance hint, or a record naming none, is not checked. A host whose server was rebuilt is registered
        again (onboard.sh), which records its new instance."""
        instance = hints.get("awsInstanceID")
        known = sorted({record.get("instanceId"), record.get("previousInstanceId"),
                        record.get("sourceInstanceId")} - {None, ""})
        if instance and known and instance not in known:
            raise FailClosed(f"source server {source_server_id} replicates {instance}, but the host record {host} "
                             f"belongs to {known}: another server with the same short name? If {host} was rebuilt as "
                             f"{instance}, register it again (onboard.sh)")

    def _assert_own_record(self, host, record):
        """#125: a host record of another backend (file system) is never acted on by this one."""
        if self._own_record(record):
            return
        named = (record or {}).get("backend")
        if named:
            raise FailClosed(f"host {host} belongs to backend {named!r}, not to this orchestrator's backend "
                             f"{self.cfg.backend!r}")
        raise FailClosed(f"host {host}: its record names no backend, and backend {self.cfg.backend!r} shares its "
                         f"prefix with other backends; set \"backend\" on the record")

    def _own_record(self, record):
        """#125: True when a host record belongs to this backend (walks over every host record skip the others).
        A record naming no backend is this backend's when it claims unnamed records (Config.claims_unnamed)."""
        named = (record or {}).get("backend")
        return named == self.cfg.backend if named else self.cfg.claims_unnamed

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

    def _isolate(self, instance_id, reason):
        """Contain an instance: the isolated security groups on every network interface, then cut its live iSCSI
        sessions (#276), which a security group change alone leaves up (tracked connections are not interrupted).

        Raises FailClosed when no isolated security group is configured: nothing would be contained. Returns what was
        done to the sessions, for the caller's notification."""
        if not self.cfg.isolated_sg_ids:
            raise FailClosed(f"cannot contain {instance_id} ({reason}): no isolated security group is configured")
        self.aws.set_security_groups(instance_id, self.cfg.isolated_sg_ids, all_interfaces=True)
        cut = self._cut_sessions(instance_id)
        self._note(f"CONTAINED {instance_id}: {reason}; {cut}")
        return cut

    def _cut_sessions(self, instance_id):
        """#276: end the instance's iSCSI sessions on ONTAP. The isolated security groups are already on, so the
        instance cannot log back in.

        Sessions under the instance's own drill or recovery IQN are shut down. A session from its IPs under any other
        IQN (a G-01 violation, such as the production IQN) is not: a shutdown by IQN would also end the real owner's
        sessions. The instance is stopped instead, as it is when its sessions are still there after the shutdown.
        Never raises: what could not be done is in the returned text."""
        svm = self.cfg.svm
        try:
            ips = self.aws.instance_private_ips(instance_id)
            live = logic.sessions_from_ips(self.ontap.iscsi_sessions(svm), ips)
            if not live:
                return "no iSCSI sessions"
            iqns = sorted({(s.get("initiator") or {}).get("name") or "" for s in live})
            own = [iqn for iqn in iqns if logic.is_instance_iqn(iqn, instance_id)]
            shut = 0
            for iqn in own:
                for row in self.ontap.iscsi_cli_sessions(svm, iqn):
                    self.ontap.shutdown_iscsi_session(svm, row["tpgroup"], row["tsih"])
                    shut += 1
            if own:
                self.sleep(self.cfg.session_recheck_seconds)
            left = logic.sessions_from_ips(self.ontap.iscsi_sessions(svm), ips)
        except Exception as e:  # noqa: BLE001 - the security groups are on; say what is not done
            return f"iSCSI sessions not cut ({type(e).__name__}: {e}): check them on ONTAP"
        done = f"{shut} iSCSI session(s) shut down"
        if not left:
            return done
        names = sorted({(s.get("initiator") or {}).get("name") for s in left})
        try:
            self.aws.stop_instance(instance_id, force=True)
        except Exception as e:  # noqa: BLE001
            return (f"{done}; {len(left)} session(s) as {names} remain and the instance could not be stopped "
                    f"({type(e).__name__}: {e}): stop it")
        return f"{done}; {len(left)} session(s) as {names} remain, so the instance is being stopped"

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

    def _igroups_mapping(self, luns):
        """#278: every igroup that maps any of these LUNs, found from the LUNs themselves (by uuid). _prod_luns finds
        the LUNs through the igroups that hold the host's IQN, so it never sees a second igroup that maps the same LUN
        to another initiator; the checks before a restore or an IQN rotation read this list instead."""
        names = set()
        for lun in luns:
            for lun_map in self.ontap.lun_maps(self.cfg.svm, **{"lun.uuid": lun["uuid"]}):
                names.add((lun_map.get("igroup") or {}).get("name"))
        return sorted(names - {None})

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
            "bootLogin": rec.get("bootLogin") is True,  # #327: a stored "false" must not turn it on
            # #244: the guest waits at most this long for DRS's post-convert step (an OPTIMAL launch finishes it
            # about 10 minutes after the first boot) before any iSCSI work.
            "postConvertWaitSeconds": POST_CONVERT_WAIT_SECONDS,
        }
        plan.update(extra or {})
        return plan

    @staticmethod
    def _anomaly_since(record):
        """When the host's anomaly started (aware datetime), or None without one.

        Fails closed when the time is unreadable or has no time zone: it must never switch the anomaly gate off.
        """
        since = (record.get("anomaly") or {}).get("since")
        try:
            value = logic.parse_iso(since) if since else None
        except ValueError:
            raise FailClosed(f"host record anomaly.since {since!r} is unreadable") from None
        if value is not None and value.tzinfo is None:
            raise FailClosed(f"host record anomaly.since {since!r} has no time zone; write it in UTC (…Z)")
        return value

    def _cg_members(self, cg):
        """Member volume names of a consistency group (the listing from cgs_for_volume carries no members)."""
        full = self.ontap.cg(self.cfg.svm, cg["name"]) or cg
        return {v if isinstance(v, str) else (v or {}).get("name") for v in full.get("volumes") or []} - {None}

    def _find_snapshot(self, volume_uuid, name):
        """The snapshot called exactly `name` on the volume, or None. The ONTAP name filter also takes patterns, so
        the exact match is checked here."""
        return next((s for s in self.ontap.snapshots(volume_uuid, name) if s["name"] == name), None)

    def _has_snapshot(self, volume, name):
        """True when the volume (an ONTAP volume record) holds a snapshot called exactly `name`."""
        return self._find_snapshot(volume["uuid"], name) is not None

    def _igroup_members(self, name):
        return self._members(self.ontap.igroup(self.cfg.svm, name))

    @staticmethod
    def _members(igroup):
        return {i["name"] for i in (igroup or {}).get("initiators", [])}
