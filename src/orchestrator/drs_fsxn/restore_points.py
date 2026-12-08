"""Locked restore points (#180): the snapshot ladder on the production volumes.

ensure_ladder is run by onboard.sh (an operator action). It may add or lengthen a locked snapshot policy and take a
first locked snapshot; it never removes a policy, shortens a retention or deletes a snapshot. Every lock it sets is
clipped to lock_max_hours (logic.capped_expiry).
"""

import json

from . import logic
from .config import normalize_host
from .logic import FailClosed


class RestorePointsMixin:
    VOLUME_FIELDS = "uuid,name,snapshot_locking_enabled,snapshot_policy"  # only the ladder asks ONTAP for these

    def _host_record(self, hostname):
        host = normalize_host(hostname)
        rec = self.aws.get_json_param(self.cfg.host_param(host))
        if not rec or not rec.get("iqn"):
            raise FailClosed(f"host {host} is not registered ({self.cfg.host_param(host)})")
        return host, rec

    def _host_volumes(self, rec):
        return sorted({logic.lun_volume(lun) for lun in self._prod_luns(rec["iqn"])})

    @staticmethod
    def _ladder_copies(schedules, cap_hours):
        """Validated policy copies from [{"schedule", "count", "retentionHours"}]; ValueError before any write."""
        copies = []
        for s in schedules or []:
            name, count, hours = s.get("schedule"), s.get("count"), s.get("retentionHours")
            if name not in logic.LADDER_SCHEDULES:
                raise ValueError(f"unknown schedule {name!r}; use one of {list(logic.LADDER_SCHEDULES)}")
            for key, v in (("count", count), ("retentionHours", hours)):
                if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                    raise ValueError(f"{key} must be a positive integer for schedule {name}")
            if hours > cap_hours:
                raise ValueError(f"retention {hours} h for {name} exceeds lock_max_hours ({cap_hours} h)")
            copies.append({"schedule": {"name": name}, "count": count,
                           "retention_period": logic.hours_duration(hours), "prefix": f"{logic.LADDER_PREFIX}{name}"})
        if not copies:
            raise ValueError("no schedules given")
        if len({c["schedule"]["name"] for c in copies}) != len(copies):
            raise ValueError("a schedule is listed twice")
        return copies

    def _ensure_policy(self, copies):
        """Create the ladder policy, or lengthen it. Never lowers a count or a retention, never drops a schedule."""
        svm, name = self.cfg.svm, logic.LADDER_POLICY
        pol = self.ontap.snapshot_policy(svm, name)
        if not pol:
            self.ontap.create_snapshot_policy(svm, name, copies)
            self._note(f"#180: created snapshot policy {name}")
            return
        self._check_policy_within_cap(pol)  # one policy per SVM: another host's longer copy would outlive the cap
        if pol.get("enabled") is False:
            self.ontap.enable_snapshot_policy(pol["uuid"])
            self._note(f"#180: enabled snapshot policy {name} (it was disabled)")
        have = {(c.get("schedule") or {}).get("name"): c for c in pol.get("copies") or []}
        for want in copies:
            cur = have.get(want["schedule"]["name"])
            if cur is None:
                self.ontap.add_policy_schedule(pol["uuid"], want)
                self._note(f"#180: added {want['schedule']['name']} to {name}")
                continue
            body = {}
            if int(cur.get("count") or 0) < want["count"]:
                body["count"] = want["count"]
            cur_h = logic.duration_hours(cur.get("retention_period"))
            want_h = logic.duration_hours(want["retention_period"])
            if cur_h is None or cur_h < want_h:
                body["retention_period"] = want["retention_period"]
            if body:
                self.ontap.patch_policy_schedule(pol["uuid"], cur["schedule"]["uuid"], body)
                self._note(f"#180: lengthened {name}/{want['schedule']['name']}: {body}")

    def _check_policy_within_cap(self, pol):
        """ValueError before any write when an existing copy locks longer than lock_max_hours, or its retention
        cannot be read (it could be longer)."""
        cap = self.cfg.lock_max_hours
        for c in pol.get("copies") or []:
            sched, text = (c.get("schedule") or {}).get("name"), c.get("retention_period")
            hours = logic.duration_hours(text)
            if text and hours is None:
                raise ValueError(f"retention {text!r} of {pol['name']}/{sched} cannot be read, so it cannot be "
                                 f"checked against lock_max_hours ({cap} h); fix it on ONTAP first")
            if hours is not None and hours > cap:
                raise ValueError(f"{pol['name']}/{sched} already keeps locks {hours} h, beyond lock_max_hours "
                                 f"({cap} h); shorten it on ONTAP first")

    def _policy_in_effect(self):
        """The ladder policy as ONTAP has it after the change; fails closed when it is missing or disabled."""
        pol = self.ontap.snapshot_policy(self.cfg.svm, logic.LADDER_POLICY)
        if not pol:
            raise FailClosed(f"#180: snapshot policy {logic.LADDER_POLICY} is missing after the change")
        if pol.get("enabled") is False:
            raise FailClosed(f"#180: snapshot policy {logic.LADDER_POLICY} is disabled after the change")
        return [{"schedule": (c.get("schedule") or {}).get("name"), "count": c.get("count"),
                 "retentionHours": logic.duration_hours(c.get("retention_period"))} for c in pol.get("copies") or []]

    def _apply_policy(self, rec, volumes):
        """Attach the ladder to the volume, or to the host's consistency group (members: locking on, policy none)."""
        svm, previous = self.cfg.svm, {}
        vol_objs = {v: self.ontap.volume(svm, v, fields=self.VOLUME_FIELDS) for v in volumes}
        if len(volumes) > 1:
            cg_name = rec.get("consistencyGroup")
            if not cg_name:
                raise FailClosed(f"G-09: LUNs span volumes {volumes} but no consistencyGroup is configured; "
                                 "a locked ladder needs consistency-group snapshots")
            cg = self.ontap.cg(svm, cg_name)
            if not cg:
                raise FailClosed(f"consistency group {cg_name} not found")
            member_policy, target = "none", "cg"
        else:
            cg, member_policy, target = None, logic.LADDER_POLICY, "volume"
        for v, o in vol_objs.items():  # locking first: a policy with retention needs locking on its volumes
            cur = (o.get("snapshot_policy") or {}).get("name")
            previous[v] = cur
            if cur != member_policy or o.get("snapshot_locking_enabled") is not True:
                self.ontap.set_volume_snapshot_policy(o["uuid"], member_policy, enable_locking=True)
        if cg is not None:
            if ((cg.get("snapshot_policy") or {}).get("name")) != logic.LADDER_POLICY:
                self.ontap.set_cg_snapshot_policy(cg["uuid"], logic.LADDER_POLICY)
            back = self.ontap.cg(svm, cg["name"]) or {}
            if ((back.get("snapshot_policy") or {}).get("name")) != logic.LADDER_POLICY:
                raise FailClosed(f"#180: snapshot policy on consistency group {cg['name']} is not "
                                 f"{logic.LADDER_POLICY} after the change")
        for v in volumes:  # read back: a ladder that did not take must not look like protection
            o = self.ontap.volume(svm, v, fields=self.VOLUME_FIELDS)
            if o.get("snapshot_locking_enabled") is not True:
                raise FailClosed(f"#180: snapshot locking is not enabled on {v} after the change")
            if (o.get("snapshot_policy") or {}).get("name") != member_policy:
                raise FailClosed(f"#180: snapshot policy on {v} is not {member_policy} after the change")
        return target, previous, vol_objs

    def _first_snapshot(self, rec, volumes, vol_objs, hours):
        """One locked snapshot now, so a drill works before the first scheduled one; skipped when one exists."""
        now = self._now()
        if all(any(s["name"].startswith(logic.LADDER_PREFIX) and logic.is_locked(s, now)
                   for s in self.ontap.snapshots(o["uuid"], f"{logic.LADDER_PREFIX}*"))
               for o in vol_objs.values()):
            return None
        name = f"{logic.LADDER_PREFIX}onboard_{int(self.clock())}"
        expiry, clipped = logic.capped_expiry(now, hours * 3600, self.cfg.lock_max_hours)
        if len(volumes) > 1:
            cg = self.ontap.cg(self.cfg.svm, rec["consistencyGroup"])
            self.ontap.create_cg_snapshot(cg["uuid"], name, "drs-fsxn ladder: first locked restore point")
        else:
            self.ontap.create_snapshot(vol_objs[volumes[0]]["uuid"], name, "drs-fsxn ladder: first locked restore point")
        for o in vol_objs.values():
            snap = next(s for s in self.ontap.snapshots(o["uuid"], name) if s["name"] == name)
            self.ontap.set_snapshot_expiry(o["uuid"], snap["uuid"], logic.iso_utc(expiry))
        self._note(f"#180: first locked snapshot {name} until {logic.iso_utc(expiry)}" + (" (capped)" if clipped else ""))
        return name

    def ensure_ladder(self, hostname, schedules, first_snapshot=True):
        copies = self._ladder_copies(schedules, self.cfg.lock_max_hours)
        host, rec = self._host_record(hostname)
        volumes = self._host_volumes(rec)
        if len(volumes) > 1 and not rec.get("consistencyGroup"):
            raise FailClosed(f"G-09: LUNs span volumes {volumes} but no consistencyGroup is configured; "
                             "a locked ladder needs consistency-group snapshots")
        self._ensure_policy(copies)
        policy_copies = self._policy_in_effect()
        target, previous, vol_objs = self._apply_policy(rec, volumes)
        first = None
        if first_snapshot:
            hours = max(c["retentionHours"] for c in schedules)
            first = self._first_snapshot(rec, volumes, vol_objs, hours)
        return {"host": host, "volumes": volumes, "policy": logic.LADDER_POLICY, "policyCopies": policy_copies,
                "target": target,
                "previousPolicies": previous, "firstSnapshot": first, "notes": self.log}

    CLONE_FIELDS = "uuid,name,clone.is_flexclone,clone.parent_volume.name,clone.parent_snapshot.name"

    def _mark_verified(self, instance_id, hostname):
        """A drill passed: record the locked snapshot its clones came from as lastVerifiedGood and extend that
        snapshot's lock to verified_lock_hours (capped, never shortened). Returns the mark, or None with a note."""
        svm, tag = self.cfg.svm, logic.drill_tag(instance_id)
        host, rec = self._host_record(hostname)
        parents = {}
        for c in self.ontap.volumes(svm, f"{tag}_*", fields=self.CLONE_FIELDS):
            clone = c.get("clone") or {}
            parents[(clone.get("parent_volume") or {}).get("name")] = (clone.get("parent_snapshot") or {}).get("name")
        names = set(parents.values())
        if not parents or None in parents or None in names or len(names) != 1:
            self._note(f"#180: verified-good not marked: the drill clones of {instance_id} name no common snapshot "
                       f"({parents})")
            return None
        name, now = names.pop(), self._now()
        found = {}
        for v in sorted(parents):
            vol = self.ontap.volume(svm, v)
            snap = next((s for s in self.ontap.snapshots(vol["uuid"], name) if s["name"] == name), None)
            if not snap or not logic.is_locked(snap, now):
                self._note(f"#180: verified-good not marked: {v}@{name} is not a locked restore point")
                return None
            found[v] = (vol["uuid"], snap)
        anomaly = self._anomaly_since(rec)
        if anomaly is not None and any(logic._iso(s["create_time"]) >= anomaly for _, s in found.values()):
            self._note(f"#180: verified-good not marked: {name} is not older than the anomaly at "
                       f"{logic.iso_utc(anomaly)}")
            return None
        held, clipped = self._hold_verified(found.values(), now)
        created = min(logic._iso(s["create_time"]) for _, s in found.values())
        mark = {"snapshot": name, "createTime": logic.iso_utc(created), "verifiedAt": logic.iso_utc(now),
                "instanceId": instance_id, "jobId": self._drill_job(instance_id), "lockUntil": logic.iso_utc(min(held))}
        rec = self.aws.get_json_param(self.cfg.host_param(host)) or rec  # fresh: another writer may have run meanwhile
        anomaly = self._anomaly_since(rec)
        if anomaly is not None and created >= anomaly:
            self._note(f"#180: verified-good not marked: an anomaly since {logic.iso_utc(anomaly)} was recorded "
                       f"while the drill finished")
            return None
        history = [mark] + [h for h in rec.get("verifiedHistory") or []
                            if (h.get("snapshot"), h.get("instanceId")) != (name, instance_id)]
        last = rec.get("lastVerifiedGood") or {}
        if self._newer_point(last, created, name):
            self._note(f"#180: {name} verified; lastVerifiedGood stays the newer {last['snapshot']}")
            latest = last
        else:
            latest = mark
        self._update_host_record(host, {"lastVerifiedGood": latest, "verifiedHistory": history[:5]})
        self._note(f"#180: verified-good {name}, locked until {mark['lockUntil']}" + (" (capped)" if clipped else ""))
        return mark

    def _hold_verified(self, vol_snaps, now):
        """Extend each (volume uuid, snapshot) lock to verified_lock_hours (capped, never shortened).
        Returns (lock expiry per snapshot, clipped)."""
        target, clipped = logic.capped_expiry(now, self.cfg.verified_lock_hours * 3600, self.cfg.lock_max_hours)
        held = []
        for vol_uuid, snap in vol_snaps:
            current = logic.lock_expiry(snap)
            if current is None or current < target:
                self.ontap.set_snapshot_expiry(vol_uuid, snap["uuid"], logic.iso_utc(target))
                current = target
            held.append(current)
        return held, clipped

    # ------------------------------------------------------------------ anomaly (scheduled check, operator clear)
    ANOMALY_FIELDS = "uuid,name,space.size,space.snapshot.used"

    MIN_SAMPLE_HOURS = 0.75  # a re-delivered event or a Lambda retry minutes later must not divide growth by minutes

    def ladder_check(self):
        """#180, hourly: per protected volume, compare snapshot space with the previous sample in <prefix>/ladder.

        Growth of anomaly_growth_pct percent of the volume per hour or more sets the anomaly on every host using the
        volume (since = the previous sample: snapshots after it may hold damaged data), then freezes (extends) the
        verified-good lock and alerts. Each volume is sampled once per run, whichever hosts share it. A sample less
        than MIN_SAMPLE_HOURS old is neither compared nor replaced. The anomaly is recorded before the freeze; a
        freeze that fails stays `frozen: false` and is retried next run. A hit whose host record could not be written
        is kept as `pending` in the volume's sample and raised again next run. An anomaly already set is never
        overwritten; only clear_anomaly removes it. Hosts on snapshotSelection=latest are skipped. One failing host
        or volume never stops the rest; errors send one SNS per run."""
        now = self._now()
        report = {"checked": 0, "anomalies": [], "errors": []}
        hosts = self._ladder_hosts(report)
        samples, hits = self._ladder_samples(hosts, now, report)
        unrecorded = set()
        for host, (rec, vols) in hosts.items():
            mine = sorted(hits[v] + (v,) for v in vols if v in hits)  # (since, pct, volume)
            try:
                new = self._ladder_record(host, rec, mine, now, report)
                if new:
                    report["anomalies"].append(new)
            except Exception as e:  # noqa: BLE001
                unrecorded.update(v for _, _, v in mine)
                self._ladder_error(report, host, e)
        for v, sample in samples.items():
            if v in unrecorded:
                since, pct = hits[v]
                sample = {**sample, "pending": {"since": logic.iso_utc(since), "pct": pct}}
            try:
                self.aws.put_param(self.cfg.ladder_param(v), json.dumps(sample))
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, f"volume {v}", e)
        if report["errors"]:
            self.aws.notify(self.cfg.sns_topic, "DRS-FSxN: ladder check needs attention", json.dumps(report))
        return report

    def _ladder_error(self, report, subject, e):
        self._note(f"#180 ladder_check: {subject} failed ({type(e).__name__}: {e})")
        report["errors"].append({"host" if not subject.startswith("volume ") else "volume":
                                 subject.removeprefix("volume "), "error": f"{type(e).__name__}: {e}"})

    def _ladder_hosts(self, report):
        """host -> (record, its volumes) for every host with locked restore points."""
        hosts = {}
        path = self.cfg.host_param("").rstrip("/")
        for name in sorted(self.aws.list_params(path)):
            host = name[len(path) + 1:]
            try:
                rec = self.aws.get_json_param(self.cfg.host_param(host))
                if not isinstance(rec, dict) or not rec.get("iqn"):
                    raise FailClosed("host record unreadable or without an iqn")
                if rec.get("snapshotSelection") != "latest":
                    hosts[host] = (rec, self._host_volumes(rec))
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, host, e)
        return hosts

    def _ladder_samples(self, hosts, now, report):
        """One sample per volume: (new samples to store, volume -> (since, pct) for growth over the threshold)."""
        samples, hits = {}, {}
        for v in sorted({v for _, vols in hosts.values() for v in vols}):
            try:
                vol = self.ontap.volume(self.cfg.svm, v, fields=self.ANOMALY_FIELDS) or {}
                space = vol.get("space") or {}
                used, size = (space.get("snapshot") or {}).get("used"), space.get("size")
                if not isinstance(used, int) or not isinstance(size, int):
                    raise FailClosed(f"snapshot space not readable ({space})")
                prev = self.aws.get_json_param(self.cfg.ladder_param(v))
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, f"volume {v}", e)
                continue
            report["checked"] += 1
            prev = prev if isinstance(prev, dict) else {}
            pending = prev.get("pending") if isinstance(prev.get("pending"), dict) else None
            if pending:
                try:
                    hits[v] = (logic._iso(pending["since"]), pending["pct"])
                except (KeyError, ValueError, TypeError):
                    pass
            try:
                prev_at = logic._iso(prev["at"]) if isinstance(prev.get("used"), int) else None
            except (KeyError, ValueError, TypeError):
                prev_at = None  # an unreadable sample is replaced; the next run compares again
            hours = (now - prev_at).total_seconds() / 3600 if prev_at else None
            if hours is not None and hours < self.MIN_SAMPLE_HOURS:
                continue  # keep the older sample (and its pending hit) for the next run
            samples[v] = {"used": used, "at": logic.iso_utc(now)}
            if hours is not None and v not in hits and logic.growth_anomaly(prev["used"], used, size, hours,
                                                                            self.cfg.anomaly_growth_pct):
                hits[v] = (prev_at, round(logic.growth_rate(prev["used"], used, size, hours), 1))
        return samples, hits

    def _ladder_record(self, host, rec, hits, now, report):
        """Record a new anomaly (before anything that can fail), then freeze the verified point once."""
        new = None
        anomaly = rec.get("anomaly")
        if hits and not anomaly:
            since, pct, volume = hits[0]
            anomaly = {"since": logic.iso_utc(since), "volume": volume, "signal": "snapshot-growth", "pct": pct,
                       "frozen": False}
            fresh = self.aws.get_json_param(self.cfg.host_param(host)) or {}
            if fresh.get("anomaly"):
                anomaly = fresh["anomaly"]
            else:
                rec = self._update_host_record(host, {"anomaly": anomaly})
                new = {"host": host, **{k: v for k, v in anomaly.items() if k != "frozen"}}
        elif hits:
            self._note(f"#180 ladder_check: {host} grew fast again ({hits}); the anomaly since "
                       f"{anomaly.get('since')} stays")
        frozen, freeze_error = None, None
        if isinstance(anomaly, dict) and anomaly.get("frozen") is False:
            try:
                frozen = self._freeze_verified(host, rec, now)
            except Exception as e:  # noqa: BLE001 - the anomaly stays recorded; the freeze is retried next run
                freeze_error = e
                self._ladder_error(report, host, e)
        if new:
            msg = {**new, "threshold": self.cfg.anomaly_growth_pct, "verifiedLockUntil": frozen,
                   "freeze": f"failed ({freeze_error}); retried every hour" if freeze_error else "done",
                   "next": "drills and restores now pick a snapshot older than 'since'; check the host, then clear "
                           "the anomaly with the Lambda action clear_anomaly"}
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN ANOMALY {host}", json.dumps(msg))
            self._note(f"#180 ladder_check: ANOMALY {host}: {new}")
        return new

    def _freeze_verified(self, host, rec, now):
        """Keep the last verified-good point: extend its lock (capped) on every volume that holds it, then mark the
        anomaly frozen. Returns the new lockUntil, or None when the host has no verified point."""
        mark = rec.get("lastVerifiedGood") or {}
        name, until = mark.get("snapshot"), None
        if name:
            found = []
            for v in self._host_volumes(rec):
                vol = self.ontap.volume(self.cfg.svm, v)
                snap = next((s for s in self.ontap.snapshots(vol["uuid"], name) if s["name"] == name), None)
                if snap:
                    found.append((vol["uuid"], snap))
            if found:
                held, _ = self._hold_verified(found, now)
                until = logic.iso_utc(min(held))
            else:
                self._note(f"#180: verified-good {name} is gone; nothing to freeze")
        fresh = self.aws.get_json_param(self.cfg.host_param(host)) or {}
        changes = {"anomaly": {**(fresh.get("anomaly") or rec.get("anomaly") or {}), "frozen": True}}
        fresh_mark = fresh.get("lastVerifiedGood") or {}
        if until and fresh_mark.get("snapshot") == name:
            changes["lastVerifiedGood"] = {**fresh_mark, "lockUntil": until}
        self._update_host_record(host, changes)
        return until

    def clear_anomaly(self, hostname, confirm_hostname, reason):
        """#180, operator only: the anomaly was checked. Moves it to anomalyHistory (ten newest) with when and why."""
        host = normalize_host(hostname)
        if normalize_host(confirm_hostname) != host:
            raise FailClosed(f"clear_anomaly of {host} refused: confirmHostname {confirm_hostname!r} does not name it")
        if not str(reason or "").strip():
            raise FailClosed("clear_anomaly needs a reason (it is kept in the host record)")
        host, rec = self._host_record(host)
        anomaly = rec.get("anomaly")
        if not anomaly:
            return {"host": host, "cleared": None}
        entry = {**{k: v for k, v in anomaly.items() if k != "frozen"}, "clearedAt": logic.iso_utc(self._now()),
                 "reason": str(reason).strip()}
        self._update_host_record(host, {"anomalyHistory": ([entry] + list(rec.get("anomalyHistory") or []))[:10]},
                                 drop=("anomaly",))
        self._note(f"#180: anomaly on {host} cleared: {entry['reason']}")
        return {"host": host, "cleared": anomaly}

    @staticmethod
    def _newer_point(last, created, name):
        """True when the recorded lastVerifiedGood is another, newer snapshot (a mark never moves backwards)."""
        if not last.get("snapshot") or last.get("snapshot") == name:
            return False
        try:
            when = logic._iso(last.get("createTime") or "")
        except ValueError:
            return False  # an older record without createTime: the new mark replaces it
        return when.tzinfo is not None and when > created

    def _drill_job(self, instance_id):
        try:
            return (self.aws.recovery_instance(instance_id) or {}).get("jobID")
        except Exception:  # the job id is informational
            return None

    # ------------------------------------------------------------------ restore (operator only)
    def restore_luns(self, hostname, snapshot=None, confirm_hostname="", dry_run=False):
        """#180: restore the host's LUNs in place from a snapshot (default lastVerifiedGood).

        Operator-started only (scripts/restore-lun.sh). Every check runs before any write: the confirmation names
        the host, the host's instance is stopped, the snapshot exists on every volume (for several volumes: one the
        consistency group took), and no other machine holds an iSCSI session as the host's IQN. Then the damaged
        state is kept as an unlocked pre_restore_<epoch> snapshot and each LUN file is restored with single-file
        SnapRestore, which keeps every newer (locked) snapshot. Starting the host is left to the operator.
        """
        svm = self.cfg.svm
        host = normalize_host(hostname)
        if normalize_host(confirm_hostname) != host:
            raise FailClosed(f"restore of {host} refused: confirmHostname {confirm_hostname!r} does not name it")
        host, rec = self._host_record(host)
        iid = rec.get("instanceId")
        state = self.aws.instance_state(iid) if iid else "unknown"
        if state != "stopped":
            raise FailClosed(f"restore of {host} refused: its instance {iid} is {state}, not stopped; stop it first")
        name = snapshot or (rec.get("lastVerifiedGood") or {}).get("snapshot")
        if not name:
            raise FailClosed(f"restore of {host} refused: no snapshot given and no lastVerifiedGood recorded")
        luns = self._prod_luns(rec["iqn"])
        volumes = sorted({logic.lun_volume(lun) for lun in luns})
        vol_objs = {v: self.ontap.volume(svm, v) for v in volumes}
        missing = [v for v, o in vol_objs.items() if not self._has_snapshot(o, name)]
        if missing:
            raise FailClosed(f"restore of {host} refused: snapshot {name} is not on {missing} (expired or pruned?)")
        cg = self._restore_cg(rec, volumes, name)
        self._assert_only_host_initiators(host, rec["iqn"], luns)
        self._assert_no_foreign_sessions(host, iid, rec["iqn"])
        paths = sorted(lun["name"] for lun in luns)
        plan = {"host": host, "instanceId": iid, "snapshot": name, "luns": paths, "volumes": volumes,
                "dryRun": bool(dry_run)}
        if dry_run:
            self._note(f"#180: restore plan for {host}: {paths} from {name} (dry run, nothing changed)")
            return {**plan, "preRestoreSnapshot": None, "seconds": 0.0, "notes": self.log}

        start = self.clock()
        pre, kept = f"pre_restore_{int(start)}", False
        try:
            # Offline first: nothing can read or write a LUN between keeping its state and restoring it. A failure
            # from here on leaves the LUNs offline (fail closed); the alert names the kept snapshot.
            for path in paths:
                self._set_lun_offline(path)
            comment = f"drs-fsxn-pre-restore host={host} from={name}"
            if cg is not None:
                self.ontap.create_cg_snapshot(cg["uuid"], pre, comment)
            else:
                self.ontap.create_snapshot(vol_objs[volumes[0]]["uuid"], pre, comment)
            not_kept = [v for v, o in vol_objs.items() if not self._has_snapshot(o, pre)]
            if not_kept:
                raise FailClosed(f"{pre} is missing on {not_kept}; nothing was restored")
            kept = True
            self._note(f"#180: kept the current state as {pre}")
            for path in paths:
                vol = path.split("/")[2]  # /vol/<volume>/<lun>
                self.ontap.restore_file(svm, vol, name, path[len(f"/vol/{vol}"):])
                self._note(f"#180: restored {path} from {name}")
                self._lun_online(path)
        except Exception as e:  # noqa: BLE001 - alerted and raised with what was kept
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN restore FAILED: {host}",
                            json.dumps({"host": host, "snapshot": name, "preRestoreSnapshot": pre, "error": str(e),
                                        "notes": self.log}))
            state = f"the state before it is kept as {pre}" if kept else f"{pre} was not (fully) taken"
            raise FailClosed(f"restore of {host} failed ({type(e).__name__}: {e}); {state}; LUNs not yet restored "
                             "stay offline (lun modify -state online after checking them)") from e
        seconds = round(self.clock() - start, 1)
        last = {"snapshot": name, "preRestoreSnapshot": pre, "at": logic.iso_utc(self._now()), "seconds": seconds}
        try:  # the LUNs are restored; bookkeeping must not make that look like a failure
            self._update_host_record(host, {"lastRestore": last})
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN restore done: {host}",
                            json.dumps({**plan, "preRestoreSnapshot": pre, "seconds": seconds}))
        except Exception as e:  # noqa: BLE001
            self._note(f"#180: restore done, but recording it failed ({type(e).__name__}: {e})")
        return {**plan, "preRestoreSnapshot": pre, "seconds": seconds, "notes": self.log}

    def _has_snapshot(self, vol, name):
        return any(s["name"] == name for s in self.ontap.snapshots(vol["uuid"], name))

    def _assert_only_host_initiators(self, host, iqn, luns):
        """Every igroup that maps the host's LUNs holds the host's IQN and nothing else (one host per IQN)."""
        for g in sorted({lun.get("igroup") for lun in luns} - {None}):
            extra = self._igroup_members(g) - {iqn}
            if extra:
                raise FailClosed(f"restore of {host} refused: igroup {g} also holds {sorted(extra)}; another "
                                 "initiator could use the LUNs during the restore")

    def _restore_cg(self, rec, volumes, name):
        """For several volumes: the host's consistency group, which must have taken the snapshot (G-09)."""
        if len(volumes) == 1:
            return None
        cg_name = rec.get("consistencyGroup")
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
        """Sessions of the stopped host itself are stale (L-22); any other machine logged in as its IQN is not."""
        sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), iqn)
        own = logic.sessions_from_ips(sessions, self.aws.instance_private_ips(instance_id))
        foreign = [s for s in sessions if s not in own]
        if foreign:
            raise FailClosed(f"restore of {host} refused: {len(foreign)} iSCSI session(s) as {iqn} from another "
                             "machine; find and stop it first")
        if own:
            self._note(f"#180: {len(own)} stale session(s) of the stopped host ignored (L-22)")

    def _set_lun_offline(self, path):
        lun = (self.ontap.luns(self.cfg.svm, name=path, fields="uuid,name,enabled") or [None])[0]
        if not lun:
            raise FailClosed(f"LUN {path} not found")
        if lun.get("enabled") is not False:
            self.ontap.set_lun_offline(lun["uuid"])

    def _lun_online(self, path):
        lun = (self.ontap.luns(self.cfg.svm, name=path, fields="uuid,name,enabled,status.state") or [None])[0]
        if lun and lun.get("enabled") is False:
            self.ontap.set_lun_online(lun["uuid"])
            self._note(f"#180: brought {path} online after the restore")
