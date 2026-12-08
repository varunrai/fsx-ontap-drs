"""Drill workflows: FlexClone preparation, snapshot selection, teardown and the scheduled sweep."""

import json

from . import logic
from .logic import DRILL, FailClosed
from .ontap import OntapError


class DrillMixin:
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
            created = not self.ontap.volume(svm, cname)
            if created:
                self.ontap.create_flexclone(svm, cname, v, snap, comment)
                self._note(f"created FlexClone {cname} from {v}@{snap}")
            try:
                self._drop_clone_ladder(svm, cname)
            except Exception:
                if created:  # a clone left with the ladder would keep taking locked snapshots
                    self._discard_new_clone(svm, cname, iid)
                raise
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
        """Name of the snapshot every parent volume has for this drill.

        #180: by default the newest locked restore point (newestLocked); matchDrsPit takes the newest one not later
        than the DRS point in time; lastVerifiedGood re-tests the recorded verified point; latest keeps the old
        behaviour (a fresh drill snapshot). No matching restore point: fail closed, nothing is cloned.
        """
        svm, rec = self.cfg.svm, ctx["rec"]
        selection = selection or logic.DEFAULT_SELECTION
        if selection not in logic.SELECTIONS:
            raise FailClosed(f"unknown snapshotSelection '{selection}'")
        vol_objs = {v: self.ontap.volume(svm, v) for v in volumes}
        if selection == "latest":
            return self._fresh_drill_snapshot(ctx, volumes, vol_objs)
        if len(volumes) > 1:  # #196: no locked restore points across volumes
            raise FailClosed(f"{selection}: LUNs span volumes {volumes}: {logic.ONE_VOLUME}")
        by_vol = {v: self.ontap.snapshots(o["uuid"]) for v, o in vol_objs.items()}
        now = self._now()
        anomaly = self._anomaly_since(rec)
        if selection == "lastVerifiedGood":
            name = ((rec.get("lastVerifiedGood") or {}).get("snapshot")) or ""
            ok = name and all(any(s["name"] == name for s in snaps) for snaps in by_vol.values())
            name = name if ok else None
        elif selection == "matchDrsPit":
            pit = ctx["ri"].get("pointInTimeSnapshotDateTime")
            limit = logic._iso(pit) if pit else None
            if limit is None:
                raise FailClosed("G-12: matchDrsPit needs the DRS point in time, which DRS did not report")
            if anomaly is not None and anomaly < limit:
                limit = anomaly
            name = logic.pick_locked_snapshot(by_vol, now, limit)
        else:
            name = logic.pick_locked_snapshot(by_vol, now, anomaly)
        if not name:
            raise FailClosed(f"#180: no locked restore point ({selection}) on {volumes}"
                             + (f" before the anomaly at {logic.iso_utc(anomaly)}" if anomaly else "")
                             + "; set up the ladder (onboard.sh, Lambda action ensure_ladder) or set "
                               "snapshotSelection=latest for a fresh, unlocked drill snapshot")
        self._note(f"#180: drill clones {name} ({selection})")
        return name

    @staticmethod
    def _anomaly_since(rec):
        since = (rec.get("anomaly") or {}).get("since")
        try:
            value = logic._iso(since) if since else None
        except ValueError:
            raise FailClosed(f"host record anomaly.since {since!r} is unreadable") from None
        if value is not None and value.tzinfo is None:  # ambiguous: never let it switch the anomaly gate off
            raise FailClosed(f"host record anomaly.since {since!r} has no time zone; write it in UTC (…Z)")
        return value

    def _fresh_drill_snapshot(self, ctx, volumes, vol_objs):
        """snapshotSelection=latest: a drill snapshot of now (created here when missing)."""
        iid, rec = ctx["instance_id"], ctx["rec"]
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

    CLONE_LADDER_FIELDS = "uuid,name,snapshot_policy,snapshot_locking_enabled"

    def _drop_clone_ladder(self, svm, cname):
        """#201: ONTAP gives a FlexClone its parent's snapshot policy and snapshot locking (the POST ignores
        snapshot_locking_enabled and refuses snapshot_policy). Left alone, a drill clone of a protected volume takes
        its own locked snapshots and teardown cannot delete it until they expire. Set the policy to none (fail closed
        if it does not take), then turn locking off; ONTAP refuses that if a scheduled snapshot already landed on the
        clone, which only delays its teardown until that one lock expires."""
        uuid = self.ontap.volume(svm, cname)["uuid"]
        self.ontap.set_volume_snapshot_policy(uuid, "none", enable_locking=False)
        try:
            self.ontap.disable_snapshot_locking(uuid)
        except OntapError as e:
            self._note(f"#201: WARNING snapshot locking stays on for {cname} ({e}); its teardown waits until the "
                       "locked snapshot expires")
        vol = self.ontap.volume(svm, cname, fields=self.CLONE_LADDER_FIELDS) or {}
        policy = (vol.get("snapshot_policy") or {}).get("name")
        if policy != "none":
            raise FailClosed(f"#201: drill clone {cname} still has snapshot policy {policy!r}; it would take locked "
                             "snapshots that block its teardown")

    def _discard_new_clone(self, svm, cname, iid):
        """#201: remove a clone this prepare created when its ladder could not be dropped. Never masks the original
        error: a failure here is only noted (teardown and the sweep remove the clone later)."""
        try:
            vol = self.ontap.volume(svm, cname)
            if vol:
                logic.assert_drill_owned_volume(vol, iid)  # never anything but this drill's own clone
                self.ontap.delete_volume(vol["uuid"])
                self._note(f"#201: removed {cname}: its snapshot policy could not be set to none")
        except Exception as e:  # noqa: BLE001
            self._note(f"#201: could not remove {cname} ({type(e).__name__}: {e}); teardown removes it")

    def _delete_clone(self, vol):
        """Delete a drill clone. ONTAP refuses (525058) while it holds a locked snapshot (#201), and was seen to
        refuse an offline clone whose only lock had expired (lab run 9): then bring it online, set its policy to none
        and turn locking off (ONTAP accepts that only without a running lock) and delete again.
        Returns None when deleted, else why it is held."""
        try:
            self.ontap.delete_volume(vol["uuid"])
            return None
        except OntapError as e:
            if "525058" not in str(e):
                raise
        try:
            self.ontap.set_volume_state(vol["uuid"], "online")
            self.ontap.set_volume_snapshot_policy(vol["uuid"], "none", enable_locking=False)
            self.ontap.disable_snapshot_locking(vol["uuid"])
        except OntapError as e:
            return f"a locked snapshot (ONTAP: {e})"
        self.ontap.delete_volume(vol["uuid"])
        return None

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
        parents, held = set(), {}
        for vol in clones:
            why = self._delete_clone(vol)
            if why:  # its parent snapshot still backs it: keep that too
                held[vol["name"]] = why
                self._note(f"#201: {vol['name']} held by {why}; the sweep deletes it once the lock expires")
                continue
            parents.add(((vol.get("clone") or {}).get("parent_volume") or {}).get("name"))
            removed.append(f"volume:{vol['name']}")
        held_parents = {((v.get("clone") or {}).get("parent_volume") or {}).get("name")
                        for v in clones if v["name"] in held}
        removed += self._delete_drill_snapshots(tag, sorted(filter(None, parents - held_parents)))
        self._note(f"teardown {instance_id}: {removed}")
        return {"instanceId": instance_id, "removed": removed, **({"held": held} if held else {})}

    def _unmap_clone_luns(self, vol, tag):
        """Unmap every LUN of a drill clone; a map to any igroup but the drill's own stops the teardown."""
        svm = self.cfg.svm
        for lun in self.ontap.luns(svm, **{"location.volume.name": vol["name"]}):
            for mp in self.ontap.lun_maps(svm, **{"lun.name": lun["name"]}):
                if mp["igroup"]["name"] != tag:
                    raise logic.SafetyError(f"clone LUN {lun['name']} mapped to foreign igroup")
                self.ontap.unmap_lun(mp["lun"]["uuid"], mp["igroup"]["uuid"])

    def _delete_drill_snapshots(self, tag, parent_volumes):
        """Delete snapshot `tag` (ours only) from the parents; CG-owned snapshots via the CG API.

        #180: a snapshot that is locked, or whose lock cannot be read, is never deleted. A CG snapshot spans every
        member volume, so it is kept when the copy on ANY member (not only the volumes passed in) is locked, and the
        members' per-volume copies are then left alone too (ONTAP refuses deleting a CG-owned copy, L-15).
        """
        svm, removed, now = self.cfg.svm, [], self._now()
        if self.ontap.purge_recovery_queue(svm, f"{tag}_*"):
            removed.append(f"recovery-queue:{tag}_*")
        held = set()  # volumes whose copy of `tag` must stay
        for p in parent_volumes:
            for cg in self.ontap.cgs_for_volume(svm, p):
                members = self._cg_members(cg) or {p}
                if self._locked_copies(tag, members, now):
                    held |= members
                    continue
                for s in self.ontap.cg_snapshots(cg["uuid"], tag):
                    if s["name"] == tag and logic.DRILL_MARKER in (s.get("comment") or ""):
                        self.ontap.delete_cg_snapshot(cg["uuid"], s["uuid"])
                        removed.append(f"cg-snapshot:{cg['name']}@{tag}")
        held |= self._locked_copies(tag, parent_volumes, now)
        for p in parent_volumes:
            if p in held:
                continue
            pv = self.ontap.volume(svm, p)
            for s in self.ontap.snapshots(pv["uuid"], tag) if pv else []:
                if s["name"] == tag and logic.DRILL_MARKER in (s.get("comment") or "") and logic.may_delete(s, now):
                    self.ontap.delete_snapshot(pv["uuid"], s["uuid"])
                    removed.append(f"snapshot:{p}@{tag}")
        return removed

    def _cg_members(self, cg):
        """Member volume names of a consistency group (the listing from cgs_for_volume carries no members)."""
        full = self.ontap.cg(self.cfg.svm, cg["name"]) or cg
        return {v if isinstance(v, str) else (v or {}).get("name") for v in full.get("volumes") or []} - {None}

    def _locked_copies(self, tag, volumes, now):
        """#180: volumes whose snapshot `tag` is locked (or its lock unreadable); noted, never deleted."""
        locked = set()
        for v in sorted(volumes):
            vo = self.ontap.volume(self.cfg.svm, v)
            for s in self.ontap.snapshots(vo["uuid"], tag) if vo else []:
                if s["name"] == tag and not logic.may_delete(s, now):
                    locked.add(v)
                    self._note(f"#180: snapshot {v}@{tag} is locked; left in place")
        return locked

    def sweep(self):
        """Scheduled cleanup. One failing drill is recorded in report["errors"]; it never stops the others."""
        report = {"tornDown": [], "expiredRunning": [], "orphanSnapshots": [], "held": {}, "errors": []}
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
        report["restorePoints"] = {"missing": [], "expiring": [], "expired": []}
        self._sweep_step(report, "restore points", self._sweep_restore_points, report["restorePoints"])
        if report["expiredRunning"] or report["errors"] or any(report["restorePoints"].values()):
            subject = "DRS-FSxN: drill sweep needs attention"
            if report["restorePoints"]["expired"]:
                subject = "DRS-FSxN CRITICAL: verified restore point no longer locked"
            self.aws.notify(self.cfg.sns_topic, subject, json.dumps(report))
        return report

    def _sweep_restore_points(self, out):
        """#180: per host, whether a verified-good restore point exists and how long its lock still holds.
        Hosts on snapshotSelection=latest opted out of locked restore points and are skipped."""
        now = self._now()
        # A verified lock lasts min(verified, cap) hours; a wider window would flag every fresh mark as expiring.
        lock_hours = min(self.cfg.verified_lock_hours, self.cfg.lock_max_hours)
        warn = now + logic.timedelta(hours=min(self.cfg.verified_warn_hours, lock_hours / 2))
        path = self.cfg.host_param("").rstrip("/")
        for name, value in sorted(self.aws.list_params(path).items()):
            host = name[len(path) + 1:]
            try:
                rec = json.loads(value)
            except ValueError:
                out["expired"].append(host)  # an unreadable record cannot show a held restore point
                continue
            if rec.get("snapshotSelection") == "latest":
                continue
            mark = rec.get("lastVerifiedGood") or {}
            if not mark.get("snapshot"):
                out["missing"].append(host)
                continue
            until = logic.lock_expiry({logic.LOCK_FIELD: mark.get("lockUntil")})
            if until is None or until <= now:
                out["expired"].append(host)
            elif until <= warn:
                out["expiring"].append(host)

    def _sweep_step(self, report, subject, fn, *args):
        try:
            fn(*args)
        except Exception as e:  # noqa: BLE001 - keep sweeping; the failure is reported, not swallowed
            self._note(f"sweep: {subject} failed ({type(e).__name__}: {e})")
            report["errors"].append({"subject": subject, "error": f"{type(e).__name__}: {e}"})

    def _sweep_drill(self, iid, meta, report):
        state = self.aws.instance_state(iid)
        if state in logic.GONE_STATES:
            res = self.teardown(iid)
            if res.get("held"):  # #201: a clone with a running lock; retried on every sweep, not an error
                report["held"][iid] = res["held"]
            else:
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
