"""Locked restore points (#180): a ladder of locked snapshots on each protected production volume.

What lives here (the shared helpers of the restore-point code, and its setup):
  ensure_ladder   Operator action (onboard.sh). Sets up the snapshot policy (the "ladder") and takes a first locked
                  snapshot. It only adds or lengthens: it never removes a policy, shortens a retention or deletes a
                  snapshot.
  _mark_verified  After a drill passes: records the snapshot the drill cloned as the host's lastVerifiedGood and keeps
                  it locked longer.
The hourly check, the freeze and clear_anomaly are in ladder_check.py; restore_luns is in restore.py (#328).

Every lock this module sets is clipped to lock_max_hours (logic.capped_expiry).

Terms:
  host record  The host's JSON in SSM Parameter Store (iqn, instanceId, lastVerifiedGood, anomaly, ...).
  ladder       The snapshot policy logic.LADDER_POLICY; its snapshots are named logic.LADDER_PREFIX*.
  #196         ONTAP cannot lock snapshots on a volume in a consistency group, so the ladder needs all of a host's
               LUNs in one volume.
  G-09         LUNs spread over several volumes are only crash-consistent with one consistency-group snapshot.
"""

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
