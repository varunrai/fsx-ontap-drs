"""Drill workflows: FlexClone preparation, snapshot selection, teardown and the scheduled sweep.

A drill never touches production. The drill instance gets its own IQN (drill-<instance>) and sees only FlexClones of
the host's volumes, mapped through a drill-only igroup.

What lives here:
  _prepare_drill  Pick the snapshot, clone each production volume from it, map the clone LUNs. Safe to run again for
                  the same instance: a retry reuses the clones, igroup and maps it finds.
  teardown        Remove what a drill made: disk report, maps, igroup, clones and the drill snapshot.
  sweep           Scheduled: tear down drills whose instance is gone, delete orphaned drill snapshots and check each
                  host's verified-good restore point.

Names (logic.py): drill_tag(instance) = drl_<instance id without "i-">. It names the drill igroup and the drill
snapshot; clones are <tag>_<parent volume>. Everything the drill makes carries logic.DRILL_MARKER in its comment,
and nothing without it is ever deleted.

Codes used below:
  #180  Locked restore points (restore_points.py): drills clone a locked snapshot by default.
  #196  ONTAP cannot lock snapshots on a volume in a consistency group, so locked restore points need one volume.
  #201  A FlexClone inherits its parent's snapshot policy and locking; a locked snapshot blocks deleting the clone.
  G-09  LUNs over several volumes are only crash-consistent with one consistency-group snapshot.
  G-12  matchDrsPit: the ONTAP snapshot that matches the DRS point in time.
  L-15  ONTAP rejects a QoS policy when a FlexClone is created; it is set afterwards.
  L-16  Deleted clones wait 12 h in the SVM recovery queue and pin their parent snapshot; CG snapshots are deleted
        through the consistency-group API.
"""

import json

from . import logic
from .logic import DRILL, FailClosed
from .ontap import OntapError


class DrillMixin:
    # ------------------------------------------------------------------ prepare
    def _prepare_drill(self, ctx, selection):
        """Clone the host's volumes from one snapshot and map the clone LUNs to the drill igroup.

        Returns the plan the guest runs.
        """
        instance_id, svm, record = ctx["instance_id"], self.cfg.svm, ctx["rec"]
        tag = logic.drill_tag(instance_id)
        drill_iqn = logic.drill_iqn(instance_id)
        luns = self._prod_luns(record["iqn"])

        qos = None
        if self.cfg.qos_policy:  # #248: the name this SVM's policy has (a second SVM gets its own)
            qos = self.ontap.ensure_qos_policy(svm, self.cfg.qos_policy, self.cfg.qos_max_iops,
                                               self.cfg.qos_max_mbps)
        volumes = sorted({logic.lun_volume(lun) for lun in luns})
        snapshot = self._retry_snapshot(svm, tag) or self._drill_snapshot(ctx, volumes, selection)
        # The comment marks each clone as ours and carries the expiry the sweep reports on.
        comment = logic.drill_comment(instance_id, ctx["job_id"], ctx["host"], self.cfg.drill_ttl_hours,
                                      self.clock())

        # 1. One FlexClone per production volume, all from the same snapshot.
        clones = {}  # production volume -> its clone
        for volume in volumes:
            clone = logic.clone_name(instance_id, volume)
            created = not self.ontap.volume(svm, clone)
            if created:
                self.ontap.create_flexclone(svm, clone, volume, snapshot, comment)
                self._note(f"created FlexClone {clone} from {volume}@{snapshot}")
            try:
                self._drop_clone_ladder(svm, clone)
            except Exception:
                if created:  # a clone left with the ladder would keep taking locked snapshots
                    self._discard_new_clone(svm, clone, instance_id)
                raise
            if qos:  # L-15: only after the clone exists
                self.ontap.set_volume_qos(self.ontap.volume(svm, clone)["uuid"], qos)
            clones[volume] = clone

        # 2. The drill igroup, holding the drill IQN and nothing else.
        self._ensure_drill_igroup(tag, drill_iqn)

        # 3. Map each clone LUN to it, with the production LUN's ID.
        disks = []
        for lun in luns:
            volume = logic.lun_volume(lun)
            clone_path = logic.clone_lun_path(lun["name"], volume, clones[volume])
            clone_lun = (self.ontap.luns(svm, name=clone_path) or [None])[0]
            if not clone_lun:
                raise FailClosed(f"clone LUN {clone_path} not found")
            if not self.ontap.lun_maps(svm, **{"lun.name": clone_path, "igroup.name": tag}):
                self.ontap.map_lun(svm, clone_path, tag, lun.get("lunId"))
            disks.append({"serial": clone_lun["serial_number"], "sourceSerial": lun["serial_number"],
                          "lun": clone_path})
            self._note(f"mapped {clone_path} -> {tag}")

        self.aws.tag_instance(instance_id, {"drs-fsxn:mode": "drill", "drs-fsxn:host": ctx["host"]})
        return self._plan(ctx, DRILL, drill_iqn, disks, {"snapshot": snapshot, "clones": sorted(clones.values())})

    def _retry_snapshot(self, svm, tag):
        """A retry (clones of this drill exist): the snapshot they were made from, or None on a first attempt.

        The plan and any clone still missing must name the snapshot the drill started from. Selecting again could
        pick a newer one (the ladder takes a locked snapshot every few minutes), and the plan would name a snapshot
        the reused clones did not come from. Fails closed when the clones name no common snapshot.
        """
        clones = self.ontap.volumes(svm, f"{tag}_*", fields=self.CLONE_FIELDS)
        if not clones:
            return None
        parents = {logic.dig(clone, "clone", "parent_snapshot", "name") for clone in clones}
        if len(parents) != 1 or None in parents:
            raise FailClosed(f"the existing clones of drill {tag} name no common snapshot "
                             f"({sorted(str(p) for p in parents)}); tear the drill down and launch it again")
        name = parents.pop()
        self._note(f"retry: the clones of {tag} came from {name}; the drill keeps it")
        return name

    def _ensure_drill_igroup(self, tag, drill_iqn):
        """Create the drill igroup with only the drill IQN, or check the one that exists.

        Fails closed when the igroup holds another initiator, or when the drill IQN is in any other igroup: through
        that igroup the drill instance could reach other LUNs, production ones included.
        """
        svm = self.cfg.svm
        igroup = self.ontap.igroup(svm, tag)
        if not igroup:
            self.ontap.create_igroup(svm, tag, [drill_iqn])
        elif self._members(igroup) != {drill_iqn}:
            raise FailClosed(f"drill igroup {tag} has unexpected initiators")
        others = [g["name"] for g in self.ontap.igroups_with_initiator(svm, drill_iqn) if g["name"] != tag]
        if others:
            raise FailClosed(f"drill IQN {drill_iqn} present in non-drill igroups {others}")

    # ------------------------------------------------------------------ which snapshot the drill clones
    def _drill_snapshot(self, ctx, volumes, selection):
        """Name of the snapshot every parent volume has for this drill.

        #180, by snapshotSelection:
          newestLocked (default)  the newest locked restore point, older than any anomaly;
          matchDrsPit             the newest one not later than the DRS point in time (G-12), older than any anomaly;
          lastVerifiedGood        the host's recorded verified point, again, if still locked and older than any
                                  anomaly (#275);
          latest                  the old behaviour: a fresh, unlocked drill snapshot of now.
        No matching restore point: fail closed, nothing is cloned.
        """
        svm, record = self.cfg.svm, ctx["rec"]
        selection = selection or logic.DEFAULT_SELECTION
        if selection not in logic.SELECTIONS:
            raise FailClosed(f"unknown snapshotSelection '{selection}'")
        vols = {volume: self.ontap.volume(svm, volume) for volume in volumes}
        if selection == "latest":
            return self._fresh_drill_snapshot(ctx, volumes, vols)
        if len(volumes) > 1:  # #196: no locked restore points across volumes
            raise FailClosed(f"{selection}: LUNs span volumes {volumes}: {logic.ONE_VOLUME}")

        snapshots = {volume: self.ontap.snapshots(vol["uuid"]) for volume, vol in vols.items()}
        now = self._now()
        anomaly = self._anomaly_since(record)  # snapshots taken after it may hold damaged data
        if selection == "lastVerifiedGood":
            name = logic.dig(record, "lastVerifiedGood", "snapshot")
            if name:
                self._require_drillable(name, snapshots, now, anomaly)
        elif selection == "matchDrsPit":
            pit = ctx["ri"].get("pointInTimeSnapshotDateTime")
            limit = logic.parse_iso(pit) if pit else None
            if limit is None:
                raise FailClosed("G-12: matchDrsPit needs the DRS point in time, which DRS did not report")
            name = logic.pick_locked_snapshot(snapshots, now, not_after=limit, before=anomaly)
        else:  # newestLocked
            name = logic.pick_locked_snapshot(snapshots, now, before=anomaly)

        if not name:
            raise FailClosed(f"#180: no locked restore point ({selection}) on {volumes}"
                             + (f" before the anomaly at {logic.iso_utc(anomaly)}" if anomaly else "")
                             + "; set up the ladder (onboard.sh, Lambda action ensure_ladder) or set "
                               "snapshotSelection=latest for a fresh, unlocked drill snapshot")
        self._note(f"#180: drill clones {name} ({selection})")
        return name

    @staticmethod
    def _require_drillable(name, snapshots, now, anomaly):
        """#275: the recorded verified point is drilled only under the rules of the other selections: on every volume,
        locked there now, and taken before any anomaly. FailClosed names the first rule it breaks."""
        for volume, snaps in sorted(snapshots.items()):
            snap = next((s for s in snaps if s["name"] == name), None)
            if snap is None:
                raise FailClosed(f"#180: lastVerifiedGood {name} is no longer on {volume} (expired or pruned?); no "
                                 "locked restore point to drill")
            if not logic.is_locked(snap, now):
                raise FailClosed(f"#275: lastVerifiedGood {name} is not locked on {volume} (its lock expired or is "
                                 "unreadable); drill another selection, or mark a newer point with a passing drill")
            if anomaly is not None:
                try:
                    taken = logic.parse_iso(snap.get("create_time") or "")
                except ValueError:
                    taken = None
                if taken is None or taken.tzinfo is None or taken >= anomaly:
                    raise FailClosed(f"#275: lastVerifiedGood {name} was not taken before the anomaly at "
                                     f"{logic.iso_utc(anomaly)} on {volume}; it may hold the damage")

    def _fresh_drill_snapshot(self, ctx, volumes, vols):
        """snapshotSelection=latest: a drill snapshot of now, named after the drill tag (created when missing).

        Several volumes need one consistency-group snapshot (G-09); without a consistency group the host must allow
        independent per-volume snapshots explicitly.
        """
        instance_id, record = ctx["instance_id"], ctx["rec"]
        name = logic.drill_tag(instance_id)
        if all(self._has_snapshot(vols[volume], name) for volume in volumes):
            return name  # a retry: it is there already
        if len(volumes) > 1:
            if record.get("consistencyGroup"):
                return self._create_cg_snapshot(record["consistencyGroup"], name, volumes)
            self._require_inconsistent_snapshots_allowed(record, volumes)
        for volume in volumes:
            if not self._has_snapshot(vols[volume], name):
                self.ontap.create_snapshot(vols[volume]["uuid"], name, logic.DRILL_MARKER)
        return name

    def _create_cg_snapshot(self, cg_name, name, volumes):
        """G-09: one snapshot of every volume in the consistency group, at the same point in time."""
        cg = self.ontap.cg(self.cfg.svm, cg_name)
        if not cg:
            raise FailClosed(f"consistency group {cg_name} not found")
        outside = sorted(set(volumes) - self._cg_members(cg))
        if outside:  # #148: otherwise the clone of that volume fails later with "snapshot not found"
            raise FailClosed(f"G-09: consistency group {cg_name} does not hold {outside}, where LUNs are mapped to "
                             "the host's initiator: its snapshot cannot cover them. Add the volumes to the group, or "
                             "unmap those LUNs from the host")
        self.ontap.create_cg_snapshot(cg["uuid"], name, logic.DRILL_MARKER)
        self._note(f"G-09: CG snapshot {cg_name}@{name}")
        return name

    def _require_inconsistent_snapshots_allowed(self, record, volumes):
        """G-09: several volumes without a consistency group fail closed unless the host record sets
        allowInconsistentSnapshots (the clones are then not crash-consistent with each other)."""
        if record.get("allowInconsistentSnapshots") is not True:  # #327: only a JSON true allows it
            raise FailClosed(f"G-09: LUNs span volumes {volumes} but no consistencyGroup is configured")
        self._note("G-09: WARNING independent per-volume snapshots (not crash-consistent)")

    # ------------------------------------------------------------------ clone snapshot policy (#201)
    # Fields read back from a clone to check its snapshot policy.
    CLONE_LADDER_FIELDS = "uuid,name,snapshot_policy,snapshot_locking_enabled"

    # ONTAP error code for deleting a volume that holds a locked snapshot.
    LOCKED_SNAPSHOT_ERROR = "525058"

    def _drop_clone_ladder(self, svm, clone):
        """#201: take the ladder off a new drill clone.

        ONTAP gives a FlexClone its parent's snapshot policy and snapshot locking (the create call ignores
        snapshot_locking_enabled and refuses snapshot_policy). Left alone, a drill clone of a protected volume takes
        its own locked snapshots, and teardown cannot delete it until they expire.

        So: set the policy to none (fail closed if it does not take), then turn locking off. ONTAP refuses the second
        step if a scheduled snapshot already landed on the clone; that only delays its teardown until that one lock
        expires, so it is a warning. What the note says follows the read-back, not the error: a lost connection can
        come after ONTAP made the change (#222).
        """
        uuid = self.ontap.volume(svm, clone)["uuid"]
        self.ontap.set_volume_snapshot_policy(uuid, "none", enable_locking=False)
        unlock_error = None
        try:
            self.ontap.disable_snapshot_locking(uuid)
        except OntapError as e:
            unlock_error = e
        vol = self.ontap.volume(svm, clone, fields=self.CLONE_LADDER_FIELDS) or {}
        if unlock_error is not None:
            if vol.get("snapshot_locking_enabled") is False:
                self._note(f"#201: turning snapshot locking off for {clone} reported an error ({unlock_error}), but "
                           "locking is off")
            else:
                self._note(f"#201: WARNING snapshot locking stays on for {clone} ({unlock_error}); its teardown "
                           "waits until the locked snapshot expires")
        policy = logic.dig(vol, "snapshot_policy", "name")
        if policy != "none":
            raise FailClosed(f"#201: drill clone {clone} still has snapshot policy {policy!r}; it would take locked "
                             "snapshots that block its teardown")

    def _discard_new_clone(self, svm, clone, instance_id):
        """#201: remove a clone this prepare created when its ladder could not be dropped.

        Never hides the original error: a failure here is only noted (teardown and the sweep remove the clone later).
        """
        try:
            vol = self.ontap.volume(svm, clone)
            if vol:
                logic.assert_drill_owned_volume(vol, instance_id)  # never anything but this drill's own clone
                self.ontap.delete_volume(vol["uuid"])
                self._note(f"#201: removed {clone}: its snapshot policy could not be set to none")
        except Exception as e:  # noqa: BLE001
            self._note(f"#201: could not remove {clone} ({type(e).__name__}: {e}); teardown removes it")

    def _delete_clone(self, vol):
        """Delete a drill clone. Returns None when it is deleted, else why it is held.

        ONTAP refuses (LOCKED_SNAPSHOT_ERROR) while the clone holds a locked snapshot (#201). It was also seen to
        refuse an offline clone whose only lock had expired (lab run 9). Then: bring it online, set its policy to
        none, turn locking off (ONTAP accepts that only without a running lock) and delete again.
        """
        try:
            self.ontap.delete_volume(vol["uuid"])
            return None
        except OntapError as e:
            if self.LOCKED_SNAPSHOT_ERROR not in str(e):
                raise
        try:
            self.ontap.set_volume_state(vol["uuid"], "online")
            self.ontap.set_volume_snapshot_policy(vol["uuid"], "none", enable_locking=False)
            self.ontap.disable_snapshot_locking(vol["uuid"])
        except OntapError as e:
            return f"a locked snapshot (ONTAP: {e})"
        self.ontap.delete_volume(vol["uuid"])
        return None

    # ------------------------------------------------------------------ teardown
    def teardown(self, instance_id):
        """Remove everything a drill made: its disk report, LUN maps, igroup, clones and drill snapshot.

        Ownership of everything is checked before anything is removed (SafetyError otherwise). A clone ONTAP will
        not delete yet because of a running lock (#201) is reported under "held" and retried by the sweep; the drill
        snapshot it was cloned from stays too, since the clone still depends on it.
        """
        svm, tag = self.cfg.svm, logic.drill_tag(instance_id)
        removed = []
        if self.aws.delete_param(self.cfg.disk_report_param(instance_id)):
            removed.append("disk-report")
        clones = self.ontap.volumes(svm, f"{tag}_*")
        igroup = self.ontap.igroup(svm, tag)
        if not clones and not igroup:
            return {"instanceId": instance_id, "removed": removed}

        # 1. Ownership first: nothing is removed unless all of it belongs to this drill.
        if igroup:
            logic.assert_drill_owned_name(igroup["name"], instance_id)
        for clone in clones:
            logic.assert_drill_owned_volume(clone, instance_id)

        # 2. Unmap the clone LUNs, then remove the igroup.
        for clone in clones:
            self._unmap_clone_luns(clone, tag)
        if igroup:
            self.ontap.delete_igroup(igroup["uuid"])
            removed.append(f"igroup:{tag}")

        # 3. Delete the clones.
        parents, held = set(), {}  # parents of deleted clones; held clone -> why
        for clone in clones:
            why = self._delete_clone(clone)
            if why:
                held[clone["name"]] = why
                self._note(f"#201: {clone['name']} held by {why}; the sweep deletes it once the lock expires")
                continue
            parents.add(logic.dig(clone, "clone", "parent_volume", "name"))
            removed.append(f"volume:{clone['name']}")

        # 4. Delete the drill snapshot, except on parents that a held clone still depends on.
        held_parents = {logic.dig(clone, "clone", "parent_volume", "name")
                        for clone in clones if clone["name"] in held}
        removed += self._delete_drill_snapshots(tag, sorted(filter(None, parents - held_parents)))
        self._note(f"teardown {instance_id}: {removed}")
        return {"instanceId": instance_id, "removed": removed, **({"held": held} if held else {})}

    def _unmap_clone_luns(self, clone, tag):
        """Unmap every LUN of a drill clone. A map to any igroup but the drill's own stops the teardown."""
        svm = self.cfg.svm
        for lun in self.ontap.luns(svm, **{"location.volume.name": clone["name"]}):
            for lun_map in self.ontap.lun_maps(svm, **{"lun.name": lun["name"]}):
                if lun_map["igroup"]["name"] != tag:
                    raise logic.SafetyError(f"clone LUN {lun['name']} mapped to foreign igroup")
                self.ontap.unmap_lun(lun_map["lun"]["uuid"], lun_map["igroup"]["uuid"])

    @staticmethod
    def _has_drill_marker(snapshot):
        """True when the snapshot's comment carries the drill marker: only such snapshots are ours to delete."""
        return logic.DRILL_MARKER in (snapshot.get("comment") or "")

    def _delete_drill_snapshots(self, tag, parent_volumes):
        """Delete the drill snapshot `tag` (ours only) from the parent volumes. Returns what was removed.

        #180: a snapshot that is locked, or whose lock cannot be read, is never deleted. A consistency-group snapshot
        spans every member volume, so it is kept when the copy on ANY member (not only the volumes passed in) is
        locked. The members' per-volume copies are then left alone too: ONTAP deletes a copy the group owns only
        through the consistency-group API (L-16).
        """
        svm, removed, now = self.cfg.svm, [], self._now()

        # 1. Deleted clones wait in the SVM recovery queue and pin their parent snapshot (L-16): purge this drill's.
        if self.ontap.purge_recovery_queue(svm, f"{tag}_*"):
            removed.append(f"recovery-queue:{tag}_*")

        # 2. Consistency-group snapshots, through the consistency-group API.
        held = set()  # volumes whose copy of `tag` must stay
        for parent in parent_volumes:
            for cg in self.ontap.cgs_for_volume(svm, parent):
                members = self._cg_members(cg) or {parent}
                if self._locked_copies(tag, members, now):
                    held |= members
                    continue
                for snap in self.ontap.cg_snapshots(cg["uuid"], tag):
                    if snap["name"] == tag and self._has_drill_marker(snap):
                        self.ontap.delete_cg_snapshot(cg["uuid"], snap["uuid"])
                        removed.append(f"cg-snapshot:{cg['name']}@{tag}")

        # 3. Per-volume copies, unless held or locked.
        held |= self._locked_copies(tag, parent_volumes, now)
        for parent in parent_volumes:
            if parent in held:
                continue
            vol = self.ontap.volume(svm, parent)
            if not vol:
                continue
            for snap in self.ontap.snapshots(vol["uuid"], tag):
                if snap["name"] == tag and self._has_drill_marker(snap) and logic.may_delete(snap, now):
                    self.ontap.delete_snapshot(vol["uuid"], snap["uuid"])
                    removed.append(f"snapshot:{parent}@{tag}")
        return removed

    def _locked_copies(self, tag, volumes, now):
        """#180: the volumes whose snapshot `tag` is locked (or its lock unreadable); each one is noted."""
        locked = set()
        for volume in sorted(volumes):
            vol = self.ontap.volume(self.cfg.svm, volume)
            if not vol:
                continue
            for snap in self.ontap.snapshots(vol["uuid"], tag):
                if snap["name"] == tag and not logic.may_delete(snap, now):
                    locked.add(volume)
                    self._note(f"#180: snapshot {volume}@{tag} is locked; left in place")
        return locked

    # ------------------------------------------------------------------ scheduled sweep
    def sweep(self):
        """Scheduled cleanup. One failing step is recorded in report["errors"]; it never stops the others.

        1. Drills: tear down those whose instance is gone; report those still running past their expiry.
        2. Orphaned drill snapshots: the clones are gone but an earlier snapshot delete failed.
        3. #180: each host's verified-good restore point and how long its lock still holds.
        One SNS message when anything needs attention; "CRITICAL" when a verified point is no longer locked.
        """
        report = {"tornDown": [], "expiredRunning": [], "orphanSnapshots": [], "held": {}, "errors": []}

        # 1. Drills, found through the marker comment on their clones (one entry per instance).
        drills = {}  # instance id -> metadata from its clone comment
        for vol in self.ontap.volumes(self.cfg.svm, f"{logic.DRILL_PREFIX}*"):
            meta = logic.parse_drill_comment(vol.get("comment"))
            if meta and "instance" in meta:
                drills.setdefault(meta["instance"], meta)
        for instance_id, meta in drills.items():
            self._sweep_step(report, instance_id, self._sweep_drill, instance_id, meta, report)

        # 2. Orphaned drill snapshots on every volume that is not a drill clone.
        for vol in self.ontap.volumes(self.cfg.svm, "*"):
            if not vol["name"].startswith(logic.DRILL_PREFIX):
                self._sweep_step(report, vol["name"], self._sweep_orphan_snapshots, vol, drills, report)

        # 3. Verified-good restore points.
        report["restorePoints"] = {"missing": [], "expiring": [], "expired": []}
        self._sweep_step(report, "restore points", self._sweep_restore_points, report["restorePoints"])

        if report["expiredRunning"] or report["errors"] or any(report["restorePoints"].values()):
            subject = "DRS-FSxN: drill sweep needs attention"
            if report["restorePoints"]["expired"]:
                subject = "DRS-FSxN CRITICAL: verified restore point no longer locked"
            self.aws.notify(self.cfg.sns_topic, subject, json.dumps(report))
        return report

    def _sweep_step(self, report, subject, fn, *args):
        """Run one sweep step; a failure is noted and reported, and the sweep goes on."""
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - keep sweeping; the failure is reported, not swallowed
            self._note(f"sweep: {subject} failed ({type(e).__name__}: {e})")
            report["errors"].append({"subject": subject, "error": f"{type(e).__name__}: {e}"})

    def _sweep_drill(self, instance_id, meta, report):
        """Tear down a drill whose instance is gone; report one still running past its expiry (not removed)."""
        state = self.aws.instance_state(instance_id)
        if state in logic.GONE_STATES:
            result = self.teardown(instance_id)
            if result.get("held"):  # #201: a clone with a running lock; retried on every sweep, not an error
                report["held"][instance_id] = result["held"]
            else:
                report["tornDown"].append(instance_id)
        elif int(meta.get("expires", "0")) < self.clock():
            report["expiredRunning"].append(instance_id)

    def _sweep_orphan_snapshots(self, vol, drills, report):
        """Delete drill snapshots on this volume whose clones are gone and whose instance is gone."""
        for snap in self.ontap.snapshots(vol["uuid"], f"{logic.DRILL_PREFIX}*"):
            instance_id = logic.instance_id_from_tag(snap["name"])
            if not self._has_drill_marker(snap) or instance_id in drills:
                continue  # not ours, or its drill (clones found in step 1) handles it
            if self.ontap.volumes(self.cfg.svm, f"{snap['name']}_*"):
                continue  # clones still exist; their teardown owns the snapshot
            if self.aws.instance_state(instance_id) in logic.GONE_STATES:
                report["orphanSnapshots"] += self._delete_drill_snapshots(snap["name"], [vol["name"]])

    def _sweep_restore_points(self, out):
        """#180: sort hosts into out["missing"] (no verified point), out["expiring"] and out["expired"] (its lock).

        Hosts on snapshotSelection=latest opted out of locked restore points and are skipped.
        """
        now = self._now()
        # A verified lock lasts min(verified, cap) hours; a wider warning window would flag every fresh mark.
        lock_hours = min(self.cfg.verified_lock_hours, self.cfg.lock_max_hours)
        warn_until = now + logic.timedelta(hours=min(self.cfg.verified_warn_hours, lock_hours / 2))
        prefix = self.cfg.host_param("").rstrip("/")  # the SSM path every host record lives under
        for param_name, value in sorted(self.aws.list_params(prefix).items()):
            host = param_name[len(prefix) + 1:]
            try:
                record = json.loads(value)
            except ValueError:
                out["expired"].append(host)  # an unreadable record cannot show a held restore point
                continue
            if not isinstance(record, dict):  # #327: valid JSON but no object: as unreadable, and the walk goes on
                out["expired"].append(host)
                continue
            if isinstance(record, dict) and not self._own_record(record):
                continue  # #125: another backend's host (backends may share a prefix)
            if record.get("snapshotSelection") == "latest":
                continue
            mark = record.get("lastVerifiedGood") or {}
            if not mark.get("snapshot"):
                out["missing"].append(host)
                continue
            until = logic.lock_expiry({logic.LOCK_FIELD: mark.get("lockUntil")})
            if until is None or until <= now:
                out["expired"].append(host)
            elif until <= warn_until:
                out["expiring"].append(host)
