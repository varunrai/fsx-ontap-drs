"""Locked restore points (#180): a ladder of locked snapshots on each protected production volume.

What lives here:
  ensure_ladder   Operator action (onboard.sh). Sets up the snapshot policy (the "ladder") and takes a first locked
                  snapshot. It only adds or lengthens: it never removes a policy, shortens a retention or deletes a
                  snapshot.
  _mark_verified  After a drill passes: records the snapshot the drill cloned as the host's lastVerifiedGood and keeps
                  it locked longer.
  ladder_check    Hourly: watches snapshot space for sudden growth (a ransomware sign), records an anomaly and freezes
                  the verified point.
  clear_anomaly   Operator action: the anomaly was looked at; it moves to the host's anomaly history.
  restore_luns    Operator action (restore-lun.sh): restores the host's LUNs in place from a snapshot.

Every lock this module sets is clipped to lock_max_hours (logic.capped_expiry).

Terms:
  host record  The host's JSON in SSM Parameter Store (iqn, instanceId, lastVerifiedGood, anomaly, ...).
  ladder       The snapshot policy logic.LADDER_POLICY; its snapshots are named logic.LADDER_PREFIX*.
  #196         ONTAP cannot lock snapshots on a volume in a consistency group, so the ladder needs all of a host's
               LUNs in one volume.
  G-09         LUNs spread over several volumes are only crash-consistent with one consistency-group snapshot.
"""

import json

from . import logic
from .config import normalize_host
from .logic import FailClosed


class RestorePointsMixin:
    # Fields read from a production volume; only the ladder needs snapshot locking and the consistency group.
    VOLUME_FIELDS = "uuid,name,snapshot_locking_enabled,snapshot_policy,consistency_group"

    def _host_record(self, hostname):
        """(normalized host name, host record). Fails closed when the host was never registered."""
        host = normalize_host(hostname)
        record = self.aws.get_json_param(self.cfg.host_param(host))
        if not record or not record.get("iqn"):
            raise FailClosed(f"host {host} is not registered ({self.cfg.host_param(host)})")
        self._assert_own_record(host, record)
        return host, record

    def _host_volumes(self, record):
        """Sorted names of the volumes that hold the host's production LUNs."""
        memo = getattr(self, "_volumes_memo", None)  # set only while ladder_check runs
        if memo is not None and record["iqn"] in memo:
            return memo[record["iqn"]]
        volumes = sorted({logic.lun_volume(lun) for lun in self._prod_luns(record["iqn"])})
        if memo is not None:
            memo[record["iqn"]] = volumes
        return volumes

    # ------------------------------------------------------------------ ladder setup (operator, onboard.sh)
    @staticmethod
    def _ladder_copies(schedules, cap_hours):
        """Turn the operator's schedules into ONTAP snapshot-policy copies, checking them all first.

        schedules: [{"schedule": "hourly", "count": 24, "retentionHours": 48}, ...]
        Raises ValueError before anything is written to ONTAP.
        """
        copies = []
        for entry in schedules or []:
            name = entry.get("schedule")
            count = entry.get("count")
            hours = entry.get("retentionHours")
            if name not in logic.LADDER_SCHEDULES:
                raise ValueError(f"unknown schedule {name!r}; use one of {list(logic.LADDER_SCHEDULES)}")
            for key, value in (("count", count), ("retentionHours", hours)):
                # bool is a kind of int in Python: without the first test, true would pass as 1.
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError(f"{key} must be a positive integer for schedule {name}")
            if hours > cap_hours:
                raise ValueError(f"retention {hours} h for {name} exceeds lock_max_hours ({cap_hours} h)")
            copies.append({
                "schedule": {"name": name},
                "count": count,
                "retention_period": logic.hours_duration(hours),
                "prefix": f"{logic.LADDER_PREFIX}{name}",
            })
        if not copies:
            raise ValueError("no schedules given")
        if len({copy["schedule"]["name"] for copy in copies}) != len(copies):
            raise ValueError("a schedule is listed twice")
        return copies

    def _ensure_policy(self, copies):
        """Create the ladder policy, or lengthen the one that exists.

        Never lowers a count or a retention and never drops a schedule: the policy is shared by every host on the SVM.
        """
        svm, policy_name = self.cfg.svm, logic.LADDER_POLICY
        policy = self.ontap.snapshot_policy(svm, policy_name)
        if not policy:
            self.ontap.create_snapshot_policy(svm, policy_name, copies)
            self._note(f"#180: created snapshot policy {policy_name}")
            return

        # One policy per SVM: if another host's copy already locks longer than the cap, refuse before any change.
        self._check_policy_within_cap(policy)
        if policy.get("enabled") is False:
            self.ontap.enable_snapshot_policy(policy["uuid"])
            self._note(f"#180: enabled snapshot policy {policy_name} (it was disabled)")

        existing = {logic.dig(copy, "schedule", "name"): copy for copy in policy.get("copies") or []}
        for wanted in copies:
            schedule = wanted["schedule"]["name"]
            current = existing.get(schedule)
            if current is None:
                self.ontap.add_policy_schedule(policy["uuid"], wanted)
                self._note(f"#180: added {schedule} to {policy_name}")
                continue

            # The schedule is there already: raise its count or retention when ours is larger, never lower them.
            changes = {}
            if int(current.get("count") or 0) < wanted["count"]:
                changes["count"] = wanted["count"]
            current_hours = logic.duration_hours(current.get("retention_period"))
            wanted_hours = logic.duration_hours(wanted["retention_period"])
            if current_hours is None or current_hours < wanted_hours:  # None: no retention set yet
                changes["retention_period"] = wanted["retention_period"]
            if changes:
                self.ontap.patch_policy_schedule(policy["uuid"], current["schedule"]["uuid"], changes)
                self._note(f"#180: lengthened {policy_name}/{schedule}: {changes}")

    def _check_policy_within_cap(self, policy):
        """ValueError before any write when an existing copy locks longer than lock_max_hours, or when its retention
        cannot be read (it could be longer)."""
        cap = self.cfg.lock_max_hours
        for copy in policy.get("copies") or []:
            schedule = logic.dig(copy, "schedule", "name")
            retention = copy.get("retention_period")
            hours = logic.duration_hours(retention)
            if retention and hours is None:
                raise ValueError(f"retention {retention!r} of {policy['name']}/{schedule} cannot be read, so it "
                                 f"cannot be checked against lock_max_hours ({cap} h); fix it on ONTAP first")
            if hours is not None and hours > cap:
                raise ValueError(f"{policy['name']}/{schedule} already keeps locks {hours} h, beyond lock_max_hours "
                                 f"({cap} h); shorten it on ONTAP first")

    def _policy_in_effect(self):
        """The ladder's copies as ONTAP has them after the change. Fails closed when the policy is missing or
        disabled: a ladder that did not take must not look like protection."""
        policy = self.ontap.snapshot_policy(self.cfg.svm, logic.LADDER_POLICY)
        if not policy:
            raise FailClosed(f"#180: snapshot policy {logic.LADDER_POLICY} is missing after the change")
        if policy.get("enabled") is False:
            raise FailClosed(f"#180: snapshot policy {logic.LADDER_POLICY} is disabled after the change")
        return [{"schedule": logic.dig(copy, "schedule", "name"),
                 "count": copy.get("count"),
                 "retentionHours": logic.duration_hours(copy.get("retention_period"))}
                for copy in policy.get("copies") or []]

    def _apply_policy(self, volumes):
        """Put the ladder policy, with snapshot locking on, on the host's volume (#196: never a consistency group).

        Returns (the policy each volume had before, {volume name: ONTAP volume record}).
        """
        svm, policy_name = self.cfg.svm, logic.LADDER_POLICY
        vols = {volume: self.ontap.volume(svm, volume, fields=self.VOLUME_FIELDS) for volume in volumes}
        previous = {}
        for volume, vol in vols.items():
            current = logic.dig(vol, "snapshot_policy", "name")
            previous[volume] = current
            # Policy and locking are set together: ONTAP needs locking on for a policy with a retention.
            if current != policy_name or vol.get("snapshot_locking_enabled") is not True:
                self.ontap.set_volume_snapshot_policy(vol["uuid"], policy_name, enable_locking=True)

        # Read back: a ladder that did not take must not look like protection.
        for volume in volumes:
            vol = self.ontap.volume(svm, volume, fields=self.VOLUME_FIELDS)
            if vol.get("snapshot_locking_enabled") is not True:
                raise FailClosed(f"#180: snapshot locking is not enabled on {volume} after the change")
            if logic.dig(vol, "snapshot_policy", "name") != policy_name:
                raise FailClosed(f"#180: snapshot policy on {volume} is not {policy_name} after the change")
        return previous, vols

    def _first_snapshot(self, volumes, vols, hours):
        """Take one locked snapshot now, so a drill works before the first scheduled ladder snapshot.

        Skipped (returns None) when every volume already holds a locked ladder snapshot; otherwise returns the
        snapshot's name. Its lock lasts `hours`, clipped to lock_max_hours. An onboard snapshot that an earlier run
        took but could not lock is locked now instead of taking another one (#222).
        """
        now = self._now()
        if all(self._has_locked_ladder_snapshot(vol, now) for vol in vols.values()):
            return None
        expiry, clipped = logic.capped_expiry(now, hours * 3600, self.cfg.lock_max_hours)
        # ensure_ladder accepts a single volume only (#196), so volumes[0] is the host's volume.
        uuid = vols[volumes[0]]["uuid"]
        unlocked = [s for s in self.ontap.snapshots(uuid, f"{logic.LADDER_PREFIX}onboard_*") if logic.never_locked(s)]
        if unlocked:
            name = max(unlocked, key=lambda s: s.get("create_time") or "")["name"]
            self._note(f"#180: {name} was taken by an earlier run but not locked; locking it now")
        else:
            name = f"{logic.LADDER_PREFIX}onboard_{int(self.clock())}"
            self.ontap.create_snapshot(uuid, name, "drs-fsxn ladder: first locked restore point")
        for volume, vol in vols.items():
            snap = self._find_snapshot(vol["uuid"], name)
            if snap is None:  # #215
                raise FailClosed(f"#180: the first locked snapshot {name} is not on volume {volume} after it was "
                                 "created, so no lock was set; check the volume and rerun the onboarding")
            self.ontap.set_snapshot_expiry(vol["uuid"], snap["uuid"], logic.iso_utc(expiry))
        capped = " (capped)" if clipped else ""
        self._note(f"#180: first locked snapshot {name} until {logic.iso_utc(expiry)}{capped}")
        return name

    def _has_locked_ladder_snapshot(self, vol, now):
        """True when the volume holds a ladder snapshot whose lock is still running."""
        return any(s["name"].startswith(logic.LADDER_PREFIX) and logic.is_locked(s, now)
                   for s in self.ontap.snapshots(vol["uuid"], f"{logic.LADDER_PREFIX}*"))

    def ensure_ladder(self, hostname, schedules, first_snapshot=True):
        """Operator action: set up the host's locked restore points (see the module docstring)."""
        # 1. Every check runs before the first write.
        copies = self._ladder_copies(schedules, self.cfg.lock_max_hours)
        host, record = self._host_record(hostname)
        volumes = self._host_volumes(record)
        if len(volumes) > 1:  # #196
            raise FailClosed(f"LUNs of {host} span volumes {volumes}: {logic.ONE_VOLUME}")
        for volume in volumes:
            # #196 again: a consistency-group member cannot be locked even when it is alone in its group.
            vol = self.ontap.volume(self.cfg.svm, volume, fields=self.VOLUME_FIELDS)
            cg = logic.dig(vol, "consistency_group", "name")
            if cg:
                raise FailClosed(f"volume {volume} is in consistency group {cg}: ONTAP cannot lock snapshots on "
                                 "volumes in a consistency group (#196); remove the volume from the group, or "
                                 "onboard with --no-ladder")

        # 2. The policy, then the volume, then (optionally) a first locked snapshot.
        self._ensure_policy(copies)
        policy_copies = self._policy_in_effect()
        previous, vols = self._apply_policy(volumes)
        # #202: what this host asked for, so ladder_check can tell when the shared policy is weakened later.
        baseline = [{"schedule": e["schedule"], "count": int(e["count"]), "retentionHours": e["retentionHours"]}
                    for e in schedules]
        self._update_host_record(host, {"ladder": {"copies": baseline, "setAt": logic.iso_utc(self._now())}})
        first = None
        if first_snapshot:
            longest_hours = max(entry["retentionHours"] for entry in schedules)
            first = self._first_snapshot(volumes, vols, longest_hours)
        return {"host": host, "volumes": volumes, "policy": logic.LADDER_POLICY, "policyCopies": policy_copies,
                "target": "volume", "previousPolicies": previous, "firstSnapshot": first, "notes": self.log}

    # ------------------------------------------------------------------ verified-good point (after a drill)
    # Fields read from a drill clone: which volume and snapshot it was cloned from.
    CLONE_FIELDS = "uuid,name,clone.is_flexclone,clone.parent_volume.name,clone.parent_snapshot.name"

    def _mark_verified(self, instance_id, hostname):
        """A drill passed: record the snapshot its clones came from as the host's lastVerifiedGood.

        The snapshot's lock is extended to verified_lock_hours (capped, never shortened) and the mark is added to
        verifiedHistory (five newest). Returns (mark, None), or (None, why) with a note when the snapshot cannot
        count as a verified restore point; finalize puts the why in its notification (#222).
        """
        svm, tag = self.cfg.svm, logic.drill_tag(instance_id)
        host, record = self._host_record(hostname)

        # 1. Which snapshot did the drill clone? Every clone must name one and the same parent snapshot.
        parent_snapshot = {}  # parent volume name -> name of the snapshot its clone was made from
        for clone in self.ontap.volumes(svm, f"{tag}_*", fields=self.CLONE_FIELDS):
            parent_volume = logic.dig(clone, "clone", "parent_volume", "name")
            parent_snapshot[parent_volume] = logic.dig(clone, "clone", "parent_snapshot", "name")
        names = set(parent_snapshot.values())
        if not parent_snapshot or None in parent_snapshot or None in names or len(names) != 1:
            return self._not_marked(f"the drill clones of {instance_id} name no common snapshot ({parent_snapshot})")
        name = names.pop()
        now = self._now()

        # 2. The snapshot must still be locked on every volume.
        found = {}  # volume name -> (volume uuid, snapshot record)
        for volume in sorted(parent_snapshot):
            vol = self.ontap.volume(svm, volume)
            snap = self._find_snapshot(vol["uuid"], name)
            if not snap or not logic.is_locked(snap, now):
                return self._not_marked(f"{volume}@{name} is not a locked restore point")
            found[volume] = (vol["uuid"], snap)

        # 3. It must be older than any anomaly: a snapshot taken after the damage started is not a good point.
        anomaly = self._anomaly_since(record)
        if anomaly is not None and any(logic.parse_iso(snap["create_time"]) >= anomaly for _, snap in found.values()):
            return self._not_marked(f"{name} is not older than the anomaly at {logic.iso_utc(anomaly)}")

        # 4. Extend the locks, then build the mark.
        held, clipped = self._hold_verified(found.values(), now)
        created = min(logic.parse_iso(snap["create_time"]) for _, snap in found.values())
        mark = {"snapshot": name, "createTime": logic.iso_utc(created), "verifiedAt": logic.iso_utc(now),
                "instanceId": instance_id, "jobId": self._drill_job(instance_id), "lockUntil": logic.iso_utc(min(held))}

        # 5. Read the host record again: ladder_check may have recorded an anomaly while the drill was finishing.
        record = self.aws.get_json_param(self.cfg.host_param(host)) or record
        anomaly = self._anomaly_since(record)
        if anomaly is not None and created >= anomaly:
            return self._not_marked(f"an anomaly since {logic.iso_utc(anomaly)} was recorded while the drill finished")

        # 6. Record it. lastVerifiedGood never moves back to an older snapshot; a re-run of the same drill replaces
        #    its history entry instead of adding a second one.
        history = [mark] + [entry for entry in record.get("verifiedHistory") or []
                            if (entry.get("snapshot"), entry.get("instanceId")) != (name, instance_id)]
        last = record.get("lastVerifiedGood") or {}
        if self._newer_point(last, created, name):
            self._note(f"#180: {name} verified; lastVerifiedGood stays the newer {last['snapshot']}")
            latest = last
        else:
            latest = mark
        self._update_host_record(host, {"lastVerifiedGood": latest, "verifiedHistory": history[:5]})
        self._note(f"#180: verified-good {name}, locked until {mark['lockUntil']}" + (" (capped)" if clipped else ""))
        return mark, None

    def _not_marked(self, why):
        """_mark_verified's answer when the drilled snapshot cannot count as a verified restore point."""
        self._note(f"#180: verified-good not marked: {why}")
        return None, why

    def _hold_verified(self, vol_snaps, now):
        """Extend each (volume uuid, snapshot) lock to verified_lock_hours (capped, never shortened).

        Returns (the lock expiry of each snapshot, whether the cap clipped the target).
        """
        target, clipped = logic.capped_expiry(now, self.cfg.verified_lock_hours * 3600, self.cfg.lock_max_hours)
        held = []
        for volume_uuid, snap in vol_snaps:
            expiry = logic.lock_expiry(snap)
            if expiry is None or expiry < target:
                self.ontap.set_snapshot_expiry(volume_uuid, snap["uuid"], logic.iso_utc(target))
                expiry = target
            held.append(expiry)
        return held, clipped

    @staticmethod
    def _newer_point(last, created, name):
        """True when the recorded lastVerifiedGood is another, newer snapshot (a mark never moves backwards)."""
        if not last.get("snapshot") or last.get("snapshot") == name:
            return False
        try:
            when = logic.parse_iso(last.get("createTime") or "")
        except ValueError:
            return False  # an older record without createTime: the new mark replaces it
        return when.tzinfo is not None and when > created

    def _drill_job(self, instance_id):
        """The DRS job id of the drill, or None. It is informational only, so a failed lookup is ignored."""
        try:
            return (self.aws.recovery_instance(instance_id) or {}).get("jobID")
        except Exception:
            return None

    # ------------------------------------------------------------------ anomaly (hourly check, operator clear)
    # Fields read for the hourly check: volume size and the space its snapshots use.
    ANOMALY_FIELDS = "uuid,name,space.size,space.snapshot.used"
    # #202: what the drift check reads from each protected volume.
    DRIFT_FIELDS = "uuid,name,snapshot_policy,snapshot_locking_enabled"

    # A re-delivered event or a Lambda retry minutes later must not divide the growth by minutes.
    MIN_SAMPLE_HOURS = 0.75
    # #222: growth averaged over a longer gap hides a burst (50 % in one hour reads 2 %/h over a day), so such a
    # comparison is reported.
    GAP_HOURS = 2

    def ladder_check(self):
        """#180, hourly: see _ladder_check_run. #328: each host's volumes are read from ONTAP once per run (the run
        changes no LUN maps), not again for every verified-point candidate the freeze looks at."""
        self._volumes_memo = {}
        try:
            return self._ladder_check_run()
        finally:
            self._volumes_memo = None

    def _ladder_check_run(self):
        """#180, hourly: look for a sudden growth of snapshot space on every protected volume.

        Fast growth means blocks are being rewritten, as ransomware does. Each volume's snapshot space is compared
        with the sample stored by the previous run (SSM <prefix>/ladder/<volume>). Growth of anomaly_growth_pct
        percent of the volume per hour or more:
          - sets an anomaly on every host using the volume. Its `since` is the previous sample's time, because
            snapshots taken after it may hold damaged data;
          - then freezes (extends the lock of) each host's verified-good point and sends an alert.

        Rules:
          - Each volume is sampled once per run, however many hosts share it.
          - A sample younger than MIN_SAMPLE_HOURS is neither compared nor replaced.
          - The anomaly is recorded before the freeze. A freeze that fails stays `frozen: false` and is retried on
            the next run.
          - A hit whose host record could not be written is kept as `pending` in the volume's sample and raised
            again on the next run.
          - An anomaly already set is never overwritten; only clear_anomaly removes it.
          - Hosts on snapshotSelection=latest have no locked restore points and are skipped.
          - One failing host or volume never stops the rest; all errors go out in one SNS message per run.
          - A comparison over more than GAP_HOURS (missed runs) is listed in report["gaps"] and sent the same way:
            the averaged rate can hide a burst (#222).

        Then (#202) it checks that the ladder still gives each host what it was onboarded with; see _ladder_drift.
        """
        now = self._now()
        report = {"checked": 0, "anomalies": [], "drift": [], "driftCleared": [], "assumedBaselines": [],
                  "gaps": [], "errors": []}
        lookup_failed = set()
        hosts = self._ladder_hosts(report, lookup_failed)
        samples, hits = self._ladder_samples(hosts, now, report)

        # Record the anomalies, host by host.
        unrecorded = set()  # volumes whose hit could not be written to a host record
        for host, (record, volumes) in hosts.items():
            host_hits = sorted(hits[v] + (v,) for v in volumes if v in hits)  # [(since, pct, volume)], oldest first
            try:
                new = self._ladder_record(host, record, host_hits, now, report)
                if new:
                    report["anomalies"].append(new)
            except Exception as e:  # noqa: BLE001
                unrecorded.update(volume for _, _, volume in host_hits)
                self._ladder_error(report, host, e)

        # #327: a host whose lookup failed may share a volume with a hit; its volumes are unknown, so every hit stays
        # pending and is raised again next run (a host that already has the anomaly keeps it, the failed one gets it).
        if lookup_failed:
            unrecorded.update(v for v in samples if v in hits)

        # Store the new samples. A hit that reached no host record goes along as `pending` for the next run.
        for volume, sample in samples.items():
            if volume in unrecorded:
                since, pct = hits[volume]
                sample = {**sample, "pending": {"since": logic.iso_utc(since), "pct": pct}}
            try:
                self.aws.put_param(self.cfg.ladder_param(volume), json.dumps(sample))
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, f"volume {volume}", e)

        self._ladder_drift(hosts, now, report)

        if report["errors"] or report["gaps"]:
            self.aws.notify(self.cfg.sns_topic, "DRS-FSxN: ladder check needs attention", json.dumps(report))
        return report

    def _ladder_error(self, report, subject, error):
        """Note a failure and add it to report["errors"]. subject is a host name or "volume <name>"."""
        self._note(f"#180 ladder_check: {subject} failed ({type(error).__name__}: {error})")
        if subject.startswith("volume "):
            entry = {"volume": subject.removeprefix("volume ")}
        elif subject.startswith("policy "):
            entry = {"policy": subject.removeprefix("policy ")}
        else:
            entry = {"host": subject}
        entry["error"] = f"{type(error).__name__}: {error}"
        report["errors"].append(entry)

    def _ladder_drift(self, hosts, now, report):
        """#202: record, alert and clear a weakened, detached or stalled ladder, host by host.

        The baseline is the host record's `ladder` (written by ensure_ladder). A record without one (onboarded before
        #202) gets one from the policy as it is now, marked assumed, without an alert. Drift is kept in
        `ladderDrift = {since, problems}`: one alert when it appears or its problems change, one notice when it is
        gone. Nothing is repaired or frozen, and drills are not affected. A read that fails is a run error: the host's
        drift is then neither recorded nor cleared.
        """
        try:
            policy = self.ontap.snapshot_policy(self.cfg.svm, logic.LADDER_POLICY)
        except Exception as e:  # noqa: BLE001 - without the policy no host can be judged
            self._ladder_error(report, f"policy {logic.LADDER_POLICY}", e)
            return
        for host, (record, volumes) in hosts.items():
            try:
                self._ladder_drift_host(host, record, volumes, policy, now, report)
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, host, e)

    def _ladder_drift_host(self, host, record, volumes, policy, now, report):
        baseline = (record.get("ladder") or {}).get("copies")
        if not baseline:
            baseline = logic.ladder_baseline((policy or {}).get("copies"))
            if baseline:
                self._update_host_record(host, {"ladder": {"copies": baseline, "setAt": logic.iso_utc(now),
                                                           "assumed": True}})
                report["assumedBaselines"].append(host)
                self._note(f"#202 ladder_check: {host} had no ladder baseline; assumed the policy as it is now")

        # Read everything first: a failed read raises before anything is recorded or cleared.
        problems = []
        for volume in volumes:
            vol = self.ontap.volume(self.cfg.svm, volume, fields=self.DRIFT_FIELDS)
            if not vol:
                problems.append(f"volume {volume} not found")
                continue
            snaps = self.ontap.snapshots(vol["uuid"], f"{logic.LADDER_PREFIX}*")
            for problem in logic.ladder_drift_problems(policy, baseline, vol, snaps, now, self.cfg.lock_max_hours):
                if problem not in problems:
                    problems.append(problem)

        # #222: compare with the record as it is now: an overlapping run may have recorded the same drift.
        old = (self.aws.get_json_param(self.cfg.host_param(host)) or record).get("ladderDrift") or {}
        if problems:
            changed = sorted(old.get("problems") or []) != sorted(problems)
            report["drift"].append({"host": host, "problems": problems, "alerted": changed})
            if changed:
                drift = {"since": old.get("since") or logic.iso_utc(now), "problems": problems}
                self._update_host_record(host, {"ladderDrift": drift})
                message = {"host": host, **drift, "baseline": baseline,
                           "fix": self._ladder_drift_fix(host, volumes, baseline, problems),
                           "effect": "existing locked snapshots keep their locks; new ones are weaker or missing"}
                self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN LADDER DRIFT {host}", json.dumps(message))
                self._note(f"#202 ladder_check: LADDER DRIFT {host}: {problems}")
        elif old:
            self._update_host_record(host, {}, drop=("ladderDrift",))
            report["driftCleared"].append(host)
            message = {"host": host, "driftSince": old.get("since"), "problemsWere": old.get("problems")}
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN ladder restored {host}", json.dumps(message))
            self._note(f"#202 ladder_check: ladder of {host} matches its baseline again")

    def _ladder_drift_fix(self, host, volumes, baseline, problems):
        """What the drift alert tells the operator to do. Re-running onboard.sh is only offered when ensure_ladder
        would accept it (#222): it refuses a host whose LUNs span volumes, and a policy copy over the cap."""
        if len(volumes) > 1:
            return (f"the LUNs of {host} span volumes {volumes}: move them into one volume, then re-run "
                    f"scripts/onboard.sh, or set snapshotSelection=latest (no locked restore points)")
        spec = ",".join(f"{c['schedule']}:{c['count']}:{c['retentionHours']:g}" for c in baseline or []
                        if c.get("retentionHours") is not None)
        rerun = (f"re-run scripts/onboard.sh for {host} with --ladder {spec or '<schedule:count:retentionHours>'}: "
                 "it lengthens the policy again, re-attaches it and turns locking on; existing locks are not touched")
        blocking = [p for p in problems if "longer than lock_max_hours" in p or "unreadable" in p]
        if blocking:
            return (f"shorten or fix the retention on ONTAP first ({'; '.join(blocking)}): onboarding refuses a "
                    f"policy copy it cannot hold within lock_max_hours ({self.cfg.lock_max_hours:g} h); then {rerun}")
        return f"check who changed the ladder, then {rerun}"

    def _ladder_hosts(self, report, lookup_failed=None):
        """{host: (host record, its volumes)} for every host with locked restore points. Hosts whose record or LUNs
        could not be read go into lookup_failed (#327)."""
        hosts = {}
        prefix = self.cfg.host_param("").rstrip("/")  # the SSM path every host record lives under
        for param_name in sorted(self.aws.list_params(prefix)):
            host = param_name[len(prefix) + 1:]
            try:
                record = self.aws.get_json_param(self.cfg.host_param(host))
                if isinstance(record, dict) and not self._own_record(record):
                    continue  # #125: another backend's host (backends may share a prefix)
                if not isinstance(record, dict) or not record.get("iqn"):
                    raise FailClosed("host record unreadable or without an iqn")
                if record.get("snapshotSelection") != "latest":
                    hosts[host] = (record, self._host_volumes(record))
                elif record.get("ladderDrift"):  # #222: a host on latest has no ladder, so no drift to keep
                    self._update_host_record(host, {}, drop=("ladderDrift",))
                    self._note(f"#202 ladder_check: {host} is on snapshotSelection=latest; its ladder drift dropped")
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, host, e)
                if lookup_failed is not None:
                    lookup_failed.add(host)
        return hosts

    def _ladder_samples(self, hosts, now, report):
        """Sample each protected volume once and compare it with its previous sample.

        Returns (samples, hits):
          samples  {volume: new sample to store}. A volume whose previous sample is too recent is left out, so the
                   older sample is kept; if that sample carries a pending hit, it is stored again without it, and
                   ladder_check puts the hit back only when it is still not recorded (#222).
          hits     {volume: (since, pct)} for growth at or over the threshold, and for pending hits that an earlier
                   run could not record.
        """
        samples, hits = {}, {}
        for volume in sorted({v for _, volumes in hosts.values() for v in volumes}):
            # Read the snapshot space now and the previous sample. A failure skips only this volume.
            try:
                vol = self.ontap.volume(self.cfg.svm, volume, fields=self.ANOMALY_FIELDS) or {}
                space = vol.get("space") or {}
                used, size = logic.dig(space, "snapshot", "used"), space.get("size")
                if not isinstance(used, int) or not isinstance(size, int):
                    raise FailClosed(f"snapshot space not readable ({space})")
                previous = self.aws.get_json_param(self.cfg.ladder_param(volume))
            except Exception as e:  # noqa: BLE001
                self._ladder_error(report, f"volume {volume}", e)
                continue
            report["checked"] += 1
            previous = previous if isinstance(previous, dict) else {}

            # A hit an earlier run could not record is raised again; an unreadable one is ignored.
            pending = previous.get("pending")
            if isinstance(pending, dict) and pending:
                try:
                    hits[volume] = (logic.parse_iso(pending["since"]), pending["pct"])
                except (KeyError, ValueError, TypeError):
                    pass

            # How long ago was the previous sample taken? An unreadable sample is replaced; the next run compares.
            try:
                previous_at = logic.parse_iso(previous["at"]) if isinstance(previous.get("used"), int) else None
            except (KeyError, ValueError, TypeError):
                previous_at = None
            hours = (now - previous_at).total_seconds() / 3600 if previous_at else None
            if hours is not None and hours < self.MIN_SAMPLE_HOURS:
                if "pending" in previous:  # #222: else a hit recorded now would be raised again after a clear
                    samples[volume] = {k: v for k, v in previous.items() if k != "pending"}
                continue  # too soon: keep the older sample for the next run

            samples[volume] = {"used": used, "at": logic.iso_utc(now)}
            if hours is not None and hours > self.GAP_HOURS:
                report["gaps"].append({"volume": volume, "hours": round(hours, 1)})
                self._note(f"#222 ladder_check: {volume} compared over {hours:.1f} h; a burst may be averaged out")
            # Compare. A pending hit is kept as it is: its `since` is earlier.
            if hours is not None and volume not in hits and logic.growth_anomaly(
                    previous["used"], used, size, hours, self.cfg.anomaly_growth_pct):
                pct = round(logic.growth_rate(previous["used"], used, size, hours), 1)
                hits[volume] = (previous_at, pct)
        return samples, hits

    def _ladder_record(self, host, record, hits, now, report):
        """Record a new anomaly for the host (before anything that can fail), then freeze its verified point once.

        hits: [(since, pct, volume)], oldest first. Returns the new anomaly for the report, or None.
        """
        new = None
        anomaly = record.get("anomaly")
        if hits and not anomaly:
            since, pct, volume = hits[0]  # the oldest hit: the earliest time the data may be damaged from
            anomaly = {"since": logic.iso_utc(since), "volume": volume, "signal": "snapshot-growth", "pct": pct,
                       "frozen": False}
            # Read again just before the write: an anomaly another run recorded meanwhile is never replaced.
            fresh = self.aws.get_json_param(self.cfg.host_param(host)) or {}
            if fresh.get("anomaly"):
                anomaly = fresh["anomaly"]
            else:
                record = self._update_host_record(host, {"anomaly": anomaly})
                new = {"host": host, **{k: v for k, v in anomaly.items() if k != "frozen"}}
        elif hits:
            self._note(f"#180 ladder_check: {host} grew fast again ({hits}); the anomaly since "
                       f"{anomaly.get('since')} stays")

        # Freeze once per anomaly. `frozen: false` means not done yet, or it failed on an earlier run.
        frozen, freeze_error = None, None
        if isinstance(anomaly, dict) and anomaly.get("frozen") is False:
            try:
                frozen = self._freeze_verified(host, record, now, self._freeze_since(anomaly))
            except Exception as e:  # noqa: BLE001 - the anomaly stays recorded; the freeze is retried next run
                freeze_error = e
                self._ladder_error(report, host, e)

        # Alert only for an anomaly recorded in this run.
        if new:
            message = {**new, "threshold": self.cfg.anomaly_growth_pct, "verifiedLockUntil": frozen,
                       "freeze": f"failed ({freeze_error}); retried every hour" if freeze_error else "done",
                       "next": "drills and restores now pick a snapshot older than 'since'; check the host, then "
                               "clear the anomaly with the Lambda action clear_anomaly"}
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN ANOMALY {host}", json.dumps(message))
            self._note(f"#180 ladder_check: ANOMALY {host}: {new}")
        return new

    def _freeze_since(self, anomaly):
        """The anomaly's `since` for the freeze, or None when it cannot be read (the freeze then keeps
        lastVerifiedGood, as before #222, rather than failing every hour)."""
        try:
            return self._anomaly_since({"anomaly": anomaly})
        except FailClosed:
            return None

    def _freeze_candidates(self, record, since, skipped="not frozen"):
        """Verified points the freeze may keep, newest first: lastVerifiedGood, then verifiedHistory. A point not
        older than `since` may hold damage and is skipped (#222); one without a readable createTime is kept.
        `skipped` ends the note for a skipped point (the restore reuses this list, #274)."""
        marks = [record.get("lastVerifiedGood") or {}]
        marks += sorted(record.get("verifiedHistory") or [], key=lambda m: str(m.get("createTime") or ""),
                        reverse=True)
        names = []
        for mark in marks:
            name = mark.get("snapshot")
            if not name or name in names:
                continue
            try:
                created = logic.parse_iso(mark.get("createTime") or "")
            except ValueError:
                created = None
            if since is not None and created is not None and created.tzinfo is not None and created >= since:
                self._note(f"#180: verified point {name} is not older than the anomaly at {logic.iso_utc(since)}; "
                           f"{skipped}")
                continue
            names.append(name)
        return names

    def _freeze_verified(self, host, record, now, since=None):
        """Keep the newest verified-good point older than the anomaly: extend its lock (capped) on every volume that
        holds it, then mark the anomaly frozen. Returns the new lockUntil, or None when there is no such point left.
        """
        name, until = None, None
        for candidate in self._freeze_candidates(record, since):
            found = []  # (volume uuid, snapshot record) for every volume that still holds the snapshot
            for volume in self._host_volumes(record):
                vol = self.ontap.volume(self.cfg.svm, volume)
                snap = self._find_snapshot(vol["uuid"], candidate)
                if snap:
                    found.append((vol["uuid"], snap))
            if found:
                name = candidate
                held, _ = self._hold_verified(found, now)
                until = logic.iso_utc(min(held))
                self._note(f"#180: froze verified point {name} until {until}")
                break
            self._note(f"#180: verified-good {candidate} is gone; nothing to freeze")

        # Write only the keys this step owns, onto the freshest record. #292: an anomaly an operator cleared meanwhile
        # (clear_anomaly) stays cleared; the lock extension above stands.
        fresh = self.aws.get_json_param(self.cfg.host_param(host)) or {}
        if fresh.get("anomaly"):
            changes = {"anomaly": {**fresh["anomaly"], "frozen": True}}
        else:
            changes = {}
            self._note(f"#292: the anomaly on {host} was cleared during the freeze; it is not written back")
        fresh_mark = fresh.get("lastVerifiedGood") or {}
        if until and fresh_mark.get("snapshot") == name:  # a newer mark recorded meanwhile keeps its own lockUntil
            changes["lastVerifiedGood"] = {**fresh_mark, "lockUntil": until}
        if changes:
            self._update_host_record(host, changes)
        return until

    def clear_anomaly(self, hostname, confirm_hostname, reason):
        """#180, operator only: the anomaly was checked. Moves it to anomalyHistory (ten newest) with when and why."""
        host = normalize_host(hostname)
        if normalize_host(confirm_hostname) != host:
            raise FailClosed(f"clear_anomaly of {host} refused: confirmHostname {confirm_hostname!r} does not name it")
        if not str(reason or "").strip():
            raise FailClosed("clear_anomaly needs a reason (it is kept in the host record)")
        host, record = self._host_record(host)
        anomaly = record.get("anomaly")
        if not anomaly:
            return {"host": host, "cleared": None}
        entry = {**{k: v for k, v in anomaly.items() if k != "frozen"}, "clearedAt": logic.iso_utc(self._now()),
                 "reason": str(reason).strip()}
        history = ([entry] + list(record.get("anomalyHistory") or []))[:10]
        self._update_host_record(host, {"anomalyHistory": history}, drop=("anomaly",))
        self._note(f"#180: anomaly on {host} cleared: {entry['reason']}")
        return {"host": host, "cleared": anomaly}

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
