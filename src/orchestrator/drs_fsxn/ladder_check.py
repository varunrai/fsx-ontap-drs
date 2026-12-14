"""Locked restore points (#180), hourly: ladder_check and the operator's clear_anomaly.

  ladder_check    Watches snapshot space for sudden growth (a ransomware sign), records an anomaly and freezes the
                  verified point; checks that the ladder still gives each host what it was onboarded with (#202).
  clear_anomaly   Operator action: the anomaly was looked at; it moves to the host's anomaly history.

The shared helpers (_host_record, _host_volumes, the ladder policy) are in restore_points.py. Every lock is clipped to
lock_max_hours (logic.capped_expiry).
"""

import json

from . import logic
from .config import normalize_host
from .logic import FailClosed


class LadderCheckMixin:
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
