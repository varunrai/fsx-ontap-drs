"""Locked restore points (#180): restore_luns, the operator's in-place restore (restore-lun.sh).

Every check runs before any write; see restore_luns. The shared helpers (_host_record, _host_volumes) are in
restore_points.py.
"""

import json

from . import logic
from .config import normalize_host
from .logic import FailClosed


class RestoreMixin:
    # ------------------------------------------------------------------ restore (operator only)
    def restore_luns(self, hostname, snapshot=None, confirm_hostname="", dry_run=False, allow_after_anomaly=False):
        """#180: restore the host's LUNs in place from a snapshot (default: lastVerifiedGood).

        Operator-started only (scripts/restore-lun.sh). Every check runs before any write:
          - the confirmation names the host, and the host's instance is stopped;
          - the snapshot exists on every volume (for several volumes: one the consistency group took, G-09);
          - with an anomaly recorded, the snapshot was taken before it (#274): the default is then the newest
            verified point older than the anomaly; allow_after_anomaly lifts this after the operator checked it;
          - no other machine holds an iSCSI session as the host's IQN.
        Then the LUNs go offline, the damaged state is kept as an unlocked pre_restore_<epoch> snapshot, and each LUN
        file is restored with single-file SnapRestore, which keeps every newer (locked) snapshot. Starting the host
        is left to the operator.
        """
        svm = self.cfg.svm

        # 1. Checks. Nothing is written until all of them pass.
        host = normalize_host(hostname)
        if normalize_host(confirm_hostname) != host:
            raise FailClosed(f"restore of {host} refused: confirmHostname {confirm_hostname!r} does not name it")
        host, record = self._host_record(host)
        instance_id = record.get("instanceId")
        state = self.aws.instance_state(instance_id) if instance_id else "unknown"
        if state != "stopped":
            raise FailClosed(f"restore of {host} refused: its instance {instance_id} is {state}, not stopped; "
                             "stop it first")
        since = None if allow_after_anomaly else self._anomaly_since(record)  # an unreadable one fails closed
        luns = self._prod_luns(record["iqn"])
        volumes = sorted({logic.lun_volume(lun) for lun in luns})
        vols = {volume: self.ontap.volume(svm, volume) for volume in volumes}
        name = self._restore_snapshot(host, record, vols, snapshot, since)
        if allow_after_anomaly and record.get("anomaly"):
            self._note(f"#274: restore of {host} from {name} with allowAfterAnomaly: the anomaly since "
                       f"{record['anomaly'].get('since')} was not checked")
        cg = self._restore_cg(record, volumes, name)  # None for a single volume
        self._assert_only_host_initiators(host, record["iqn"], luns)
        self._assert_no_foreign_sessions(host, instance_id, record["iqn"])

        paths = sorted(lun["name"] for lun in luns)
        plan = {"host": host, "instanceId": instance_id, "snapshot": name, "luns": paths, "volumes": volumes,
                "dryRun": bool(dry_run)}
        if dry_run:
            self._note(f"#180: restore plan for {host}: {paths} from {name} (dry run, nothing changed)")
            return {**plan, "preRestoreSnapshot": None, "seconds": 0.0, "notes": self.log}

        # 2. The restore.
        start = self.clock()
        pre = f"pre_restore_{int(start)}"
        kept = False  # whether the pre-restore snapshot was taken on every volume
        try:
            # Offline first: nothing can read or write a LUN between keeping its state and restoring it. A failure
            # from here on leaves the LUNs offline (fail closed); the alert names the kept snapshot.
            for path in paths:
                self._set_lun_offline(path)

            # Keep the current (damaged) state, so the restore can be undone.
            comment = f"drs-fsxn-pre-restore host={host} from={name}"
            if cg is not None:
                self.ontap.create_cg_snapshot(cg["uuid"], pre, comment)
            else:
                self.ontap.create_snapshot(vols[volumes[0]]["uuid"], pre, comment)
            not_kept = [volume for volume, vol in vols.items() if not self._has_snapshot(vol, pre)]
            if not_kept:
                raise FailClosed(f"{pre} is missing on {not_kept}; nothing was restored")
            kept = True
            self._note(f"#180: kept the current state as {pre}")

            # Restore each LUN file and bring it back online.
            for path in paths:
                volume = path.split("/")[2]  # /vol/<volume>/<lun>
                self.ontap.restore_file(svm, volume, name, path[len(f"/vol/{volume}"):])
                self._note(f"#180: restored {path} from {name}")
                self._lun_online(path)
        except Exception as e:  # noqa: BLE001 - alerted and raised with what was kept
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN restore FAILED: {host}",
                            json.dumps({"host": host, "snapshot": name, "preRestoreSnapshot": pre, "error": str(e),
                                        "notes": self.log}))
            state = f"the state before it is kept as {pre}" if kept else f"{pre} was not (fully) taken"
            raise FailClosed(f"restore of {host} failed ({type(e).__name__}: {e}); {state}; LUNs not yet restored "
                             "stay offline (lun modify -state online after checking them)") from e

        # 3. Bookkeeping. The LUNs are restored; a failure here must not make that look like a failed restore.
        seconds = round(self.clock() - start, 1)
        last = {"snapshot": name, "preRestoreSnapshot": pre, "at": logic.iso_utc(self._now()), "seconds": seconds}
        try:
            self._update_host_record(host, {"lastRestore": last})
            self._resample_ladder(volumes)
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN restore done: {host}",
                            json.dumps({**plan, "preRestoreSnapshot": pre, "seconds": seconds}))
        except Exception as e:  # noqa: BLE001
            self._note(f"#180: restore done, but recording it failed ({type(e).__name__}: {e})")
        return {**plan, "preRestoreSnapshot": pre, "seconds": seconds, "notes": self.log}

    def _resample_ladder(self, volumes):
        """#222: after a restore, store a new snapshot-space sample for each volume. pre_restore_* now holds the
        replaced blocks, and compared with the sample from before the restore that reads as an anomaly."""
        now = logic.iso_utc(self._now())
        for volume in volumes:
            space = (self.ontap.volume(self.cfg.svm, volume, fields=self.ANOMALY_FIELDS) or {}).get("space") or {}
            used = logic.dig(space, "snapshot", "used")
            if isinstance(used, int):
                self.aws.put_param(self.cfg.ladder_param(volume), json.dumps({"used": used, "at": now}))

    def _restore_snapshot(self, host, record, vols, snapshot, since):
        """The snapshot a restore uses, checked on every volume; FailClosed when there is none it may use.

        #274: with an anomaly (`since`), a snapshot taken at or after it may hold the damage. A given name must then
        be older (by ONTAP's create_time); the default is the newest verified point older than `since` that every
        volume still holds, which is lastVerifiedGood only when that one is older. `since` is None without an
        anomaly, and when the operator passed allowAfterAnomaly.
        """
        last = (record.get("lastVerifiedGood") or {}).get("snapshot")
        if snapshot or since is None:
            name = snapshot or last
            if not name:
                raise FailClosed(f"restore of {host} refused: no snapshot given and no lastVerifiedGood recorded")
            missing = [volume for volume, vol in vols.items() if not self._has_snapshot(vol, name)]
            if missing:
                raise FailClosed(f"restore of {host} refused: snapshot {name} is not on {missing} "
                                 "(expired or pruned?)")
            if since is not None:
                taken = self._snapshot_taken(vols, name)
                if taken is None or taken >= since:
                    when = logic.iso_utc(taken) if taken else "an unreadable time"
                    raise FailClosed(f"restore of {host} refused: snapshot {name} was taken at {when}, not before the "
                                     f"anomaly at {logic.iso_utc(since)}, so it may hold the damage; pick an older "
                                     "snapshot, or pass allowAfterAnomaly (restore-lun.sh --allow-after-anomaly) "
                                     "after checking it")
            return name

        for candidate in self._freeze_candidates(record, since, skipped="not restored"):
            taken = self._snapshot_taken(vols, candidate)
            if taken is not None and taken < since:
                if candidate != last:
                    self._note(f"#274: restore of {host} uses verified point {candidate}, the newest older than the "
                               f"anomaly at {logic.iso_utc(since)} on every volume (lastVerifiedGood {last} is not)")
                return candidate
        raise FailClosed(f"restore of {host} refused: no verified point older than the anomaly at "
                         f"{logic.iso_utc(since)} is on every volume; give an older snapshot, or pass "
                         "allowAfterAnomaly (restore-lun.sh --allow-after-anomaly) after checking the newer ones")

    def _snapshot_taken(self, vols, name):
        """When snapshot `name` was taken: its latest ONTAP create_time over the volumes (aware datetime). None when a
        volume does not hold it or a time is unreadable or has no time zone."""
        times = []
        for vol in vols.values():
            snap = self._find_snapshot(vol["uuid"], name)
            try:
                taken = logic.parse_iso((snap or {}).get("create_time") or "")
            except ValueError:
                return None
            if taken.tzinfo is None:
                return None
            times.append(taken)
        return max(times) if times else None

    def _assert_only_host_initiators(self, host, iqn, luns):
        """Every igroup that maps the host's LUNs holds the host's IQN and nothing else (one host per IQN). #278: the
        igroups are read from the LUN maps, so one that maps a LUN without the host's IQN is checked too."""
        for igroup in self._igroups_mapping(luns):
            extra = self._igroup_members(igroup) - {iqn}
            if extra:
                raise FailClosed(f"restore of {host} refused: igroup {igroup} also holds {sorted(extra)}; another "
                                 "initiator could use the LUNs during the restore")

    def _restore_cg(self, record, volumes, name):
        """The host's consistency group for a restore across several volumes, or None for one volume.

        G-09: LUNs over several volumes are only consistent when restored from one consistency-group snapshot, so the
        group must hold every volume and must have taken the snapshot itself.
        """
        if len(volumes) == 1:
            return None
        cg_name = record.get("consistencyGroup")
        if not cg_name:
            raise FailClosed(f"G-09: LUNs span volumes {volumes} but no consistencyGroup is configured; "
                             "a consistent restore needs a consistency-group snapshot")
        cg = self.ontap.cg(self.cfg.svm, cg_name)
        if not cg:
            raise FailClosed(f"consistency group {cg_name} not found")
        outside = sorted(set(volumes) - self._cg_members(cg))
        if outside:
            raise FailClosed(f"consistency group {cg_name} does not hold {outside}; its snapshot would not keep "
                             "their state before the restore")
        if not any(s["name"] == name for s in self.ontap.cg_snapshots(cg["uuid"], name)):
            raise FailClosed(f"G-09: {name} was not taken by consistency group {cg_name}; restoring it would mix "
                             "points in time across volumes")
        return cg

    def _assert_no_foreign_sessions(self, host, instance_id, iqn):
        """No machine but the stopped host may hold an iSCSI session as its IQN.

        L-22: ONTAP keeps a stopped host's own sessions for over ten minutes, so those are stale and ignored. #246:
        their connections go first, and a session with no connection cannot read or write, so it is stale too. A
        session as the same IQN with a connection from any other address is a live machine that could write during
        the restore.
        """
        sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), iqn)
        own = logic.sessions_from_ips(sessions, self.aws.instance_private_ips(instance_id))
        own += [s for s in sessions if not s.get("connections") and s not in own]
        foreign = [s for s in sessions if s not in own]
        if foreign:
            raise FailClosed(f"restore of {host} refused: {len(foreign)} iSCSI session(s) as {iqn} from another "
                             "machine; find and stop it first")
        if own:
            self._note(f"#180: {len(own)} stale session(s) of the stopped host ignored (L-22)")

    def _set_lun_offline(self, path):
        """Take the LUN offline (fails closed when it does not exist; nothing to do when it is offline already)."""
        lun = (self.ontap.luns(self.cfg.svm, name=path, fields="uuid,name,enabled") or [None])[0]
        if not lun:
            raise FailClosed(f"LUN {path} not found")
        if lun.get("enabled") is not False:
            self.ontap.set_lun_offline(lun["uuid"])

    def _lun_online(self, path):
        """Bring the LUN back online after its restore, when it is offline."""
        lun = (self.ontap.luns(self.cfg.svm, name=path, fields="uuid,name,enabled,status.state") or [None])[0]
        if lun and lun.get("enabled") is False:
            self.ontap.set_lun_online(lun["uuid"])
            self._note(f"#180: brought {path} online after the restore")
