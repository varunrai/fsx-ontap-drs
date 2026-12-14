"""Readiness checks for the status page's Onboarding & readiness view (stdlib only, no I/O).

`evaluate()` turns what the collector read for one host (host record, DRS source server, production EC2
instance, DRS launch configuration and launch actions, the EC2 launch template's default version, recent drill
jobs, the onboard.sh progress record, and (#180) the host's snapshots and AWS Backup restore tests) into thirteen
checks and an overall readiness state. Severities follow the
design: anything that would make a drill or recovery unsafe or unable to attach the LUNs is `crit`.
"""

import datetime as dt
import json
import re

CHECK_IDS = ("preflight", "agent", "replication", "tag", "record",
             "launchTemplate", "launchConfig", "postLaunch", "lastDrill",
             "ladder", "verified", "backup", "anomaly")
LABELS = {"preflight": "Preflight", "agent": "DRS agent", "replication": "Replication", "tag": "Fencing tag",
          "record": "Host record", "launchTemplate": "Launch template", "launchConfig": "Launch configuration",
          "postLaunch": "Post-launch action", "lastDrill": "Last drill",
          "ladder": "Locked snapshots", "verified": "Verified restore point", "backup": "Backup restore test",
          "anomaly": "Anomaly"}
# onboard.sh step that establishes each check (5 = only after onboarding finished)
_STEP = {"preflight": 1, "agent": 2, "replication": 5, "tag": 3, "record": 3,
         "launchTemplate": 4, "launchConfig": 4, "postLaunch": 4, "lastDrill": 5,
         "ladder": 5, "verified": 5, "backup": 5, "anomaly": 5}
# while failed over, these describe the old direction and are expected to differ
_NA_FAILED_OVER = ("replication", "launchTemplate", "launchConfig", "postLaunch", "lastDrill", "verified")
# A lab drill takes about 28 minutes: DRS conversion ~15, boot ~5, trigger and reboot ~5, attach ~2.5 (L-29).
DRILL_TYPICAL_MINUTES = 28
DRILL_STALE_HOURS = 6  # a drill still in progress after this long is not treated as active
POSTLAUNCH_WAIT_MINUTES = 30  # DRS normally starts the post-launch action within ~10 min of the launch
ACTION_NAME = "FSxN attach LUNs"
TAG_KEY = "drs-fsxn:host"
LAG_WARN_SECONDS = 300
# #180 restore points: defaults when the status page configuration does not set them
LADDER_STALE_HOURS = 2      # newest locked snapshot older than this: the ladder has stopped
VERIFIED_WARN_HOURS = 48    # the verified restore point's lock runs out within this: drill again
BACKUP_TEST_MAX_AGE_DAYS = 30
# DRS replication states that are expected work after onboarding or a rescan: shown as in progress, not a warning.
SYNC_PHASE = {"INITIAL_SYNC": "transferring data", "BACKLOG": "transferring the backlog",
              "CREATING_SNAPSHOT": "creating snapshot", "RESCAN": "rescanning", "INITIATING": "starting replication"}
INITIATION_STEP = {"CREATE_SECURITY_GROUP": "creating the security group", "LAUNCH_REPLICATION_SERVER": "launching replication server",
                   "BOOT_REPLICATION_SERVER": "booting replication server", "AUTHENTICATE_WITH_SERVICE": "authenticating with DRS",
                   "DOWNLOAD_REPLICATION_SOFTWARE": "downloading replication software", "CREATE_STAGING_DISKS": "creating staging disks",
                   "ATTACH_STAGING_DISKS": "attaching staging disks", "PAIR_REPLICATION_SERVER_WITH_AGENT": "pairing with the agent",
                   "CONNECT_AGENT_TO_REPLICATION_SERVER": "connecting the agent", "START_DATA_TRANSFER": "starting data transfer"}

_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$")


def parse_progress(text):
    """onboard.sh progress record JSON -> dict, or None when missing, invalid or not version 1."""
    try:
        doc = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    return doc if isinstance(doc, dict) and doc.get("v") == 1 else None


def parse_time(value):
    """ISO-8601 text (any offset; none means UTC) -> aware datetime, or None. Shared with collector.py (#328)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def duration_seconds(duration):
    """ISO-8601 duration such as DRS lagDuration ('P1DT2H3M4.5S') -> seconds, or None. Shared with collector.py."""
    m = _DUR.match(duration or "")
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)


_time, _seconds = parse_time, duration_seconds  # the names used in this module


def _age(seconds):
    return f"{int(seconds // 86400)} d" if seconds >= 86400 else f"{int(seconds // 3600)} h" \
        if seconds >= 3600 else f"{int(seconds // 60)} min"


def _c(cid, status, text="", fix="", progress=None):
    c = {"id": cid, "label": LABELS[cid], "status": status, "text": text, "fix": fix}
    if progress is not None:
        c["progress"] = progress  # {"pct": int|None, "etaMinutes": int|None, "phase": str}
    return c


# ------------------------------------------------------------------ individual checks
# Preflight runs before onboarding installs the DRS agent, so a fresh onboarding always records "drs_agent WARN".
# The live DRS agent check covers it; ignoring it keeps a correctly onboarded host from sitting in warn forever.
_EXPECTED_PREFLIGHT_WARN = {"drs_agent"}


def _preflight(prog):
    if prog is None:
        return _c("preflight", "pending", "no progress record (onboarded before progress records or without onboard.sh)")
    pf = prog.get("preflight") if isinstance(prog.get("preflight"), dict) else None
    if pf is None:
        return _c("preflight", "pending", "no preflight result recorded")
    checks = pf.get("checks") if isinstance(pf.get("checks"), list) else []
    rows = [c for c in checks if isinstance(c, list) and len(c) > 1]
    fails = [str(c[0]) for c in rows if c[1] == "FAIL"]
    warns = [str(c[0]) for c in rows if c[1] == "WARN" and c[0] not in _EXPECTED_PREFLIGHT_WARN]
    result = pf.get("result")
    if result == "warn" and rows and not warns and not fails:  # only the expected pre-install agent warning
        result = "pass"
    flagged = fails + warns
    note = f": {', '.join(flagged)}" if flagged else ""
    if result == "pass":
        return _c("preflight", "pass", f"all checks passed (at {pf.get('at')})")
    if result == "warn":
        return _c("preflight", "warn", f"passed with warnings{note}")
    if result == "fail":
        return _c("preflight", "crit", f"failed{note}")
    return _c("preflight", "unknown", "preflight result unreadable")


def _disks(ss):
    dri = ss.get("dataReplicationInfo") or {}
    rep = dri.get("replicatedDisks") or []
    return len(rep) if rep else len((ss.get("sourceProperties") or {}).get("disks") or [])


def _agent(ss, fix, repl=None):
    if not ss:
        return _c("agent", "crit", "no DRS source server for this host", fix["onboard"])
    n = _disks(ss)
    if n > 1:
        return _c("agent", "crit", f"{n} disks replicate; only the boot disk may (iSCSI LUNs would be copied, G-04)",
                  fix["install"])
    if n == 0:
        return _c("agent", "warn", "source server reports no replicated disk yet")
    sid = ss.get("sourceServerID")
    # "Boot disk only" is just a choice made at agent install. While DRS auto-replicates new disks, a LUN attached later is copied like a
    # boot disk (issue 131: 20 iSCSI LUNs in the lab). Only an explicit True warns: an unreadable configuration is unknown, not "on".
    if (repl or {}).get("autoReplicateNewDisks") is True:
        return _c("agent", "warn", "boot disk only today, but DRS replicates new disks automatically: a LUN added later would be copied (issue 131)",
                  f"aws drs update-replication-configuration --source-server-id {sid} --no-auto-replicate-new-disks")
    return _c("agent", "pass", f"source server {sid}, boot disk only")


def _sync_progress(dri):
    """Percent done, or None. DRS can report replicatedStorageBytes == totalStorageBytes while a backlog is still
    waiting (#104), so never show more than either measure: min(replicated, total - backlog) / total."""
    disks = dri.get("replicatedDisks") or []
    total = sum(d.get("totalStorageBytes") or 0 for d in disks)
    if not total:
        return None
    done = sum(min(d.get("replicatedStorageBytes") or 0, (d.get("totalStorageBytes") or 0) - (d.get("backloggedStorageBytes") or 0))
               for d in disks)
    return max(0, min(100, int(done * 100 / total)))


def _initiation_phase(dri):
    steps = (dri.get("dataReplicationInitiation") or {}).get("steps") or []
    cur = next((x for x in steps if x.get("status") == "IN_PROGRESS"), None) or \
        next((x for x in steps if x.get("status") not in ("SUCCEEDED", "SKIPPED")), None)
    return INITIATION_STEP.get((cur or {}).get("name"), SYNC_PHASE["INITIATING"])


def _replication(ss, now):
    if not ss:
        return _c("replication", "crit", "not replicating (no source server)")
    dri = ss.get("dataReplicationInfo") or {}
    state = dri.get("dataReplicationState") or "UNKNOWN"
    if state in ("STALLED", "DISCONNECTED"):
        return _c("replication", "crit", f"replication {state.lower()}")
    if state == "CONTINUOUS":
        lag = _seconds(dri.get("lagDuration"))
        if lag is not None and lag > LAG_WARN_SECONDS:
            return _c("replication", "warn", f"continuous, lag {int(lag)} s")
        return _c("replication", "pass", "continuous")
    if state in SYNC_PHASE:
        phase = _initiation_phase(dri) if state == "INITIATING" else SYNC_PHASE[state]
        pct = _sync_progress(dri)
        eta = _time(dri.get("etaDateTime"))
        minutes = int((eta - now).total_seconds() // 60) if eta and eta > now else None
        text = phase + (f", {pct}%" if pct is not None else "") + (f", about {minutes} min left" if minutes is not None else "")
        return _c("replication", "running", text, progress={"pct": pct, "etaMinutes": minutes, "phase": phase})
    return _c("replication", "warn", state.lower().replace("_", " "))


def _tag(host, inst, fix):
    if not inst:
        return _c("tag", "crit", "production instance not found", fix["onboard"])
    value = next((t.get("Value") for t in inst.get("Tags") or [] if t.get("Key") == TAG_KEY), None)
    if value is None:
        return _c("tag", "crit", f"{TAG_KEY} tag missing: a recovery cannot stop this instance as a fence", fix["tag"])
    if value.upper() != host:
        return _c("tag", "crit", f"{TAG_KEY}={value}, expected {host}", fix["tag"])
    return _c("tag", "pass", f"{TAG_KEY}={value}")


def _record(rec, ss, inst, failed_over, fix):
    if not rec:
        return _c("record", "crit", "no host record", fix["onboard"])
    hint = (((ss or {}).get("sourceProperties") or {}).get("identificationHints") or {}).get("awsInstanceID")
    expected = (inst or {}).get("InstanceId") if failed_over or not hint else hint
    if expected and rec.get("instanceId") != expected:
        return _c("record", "crit", f"host record names {rec.get('instanceId')}, expected {expected}", fix["onboard"])
    return _c("record", "pass", f"IQN {rec.get('iqn')}")


def _launch_template(tpl, ss, inst, cfg, fix):
    iso = sorted((cfg.get("securityGroups") or {}).get("isolated") or [])
    subnet, profile = cfg.get("drSubnetId"), cfg.get("recoveryProfile")
    if not (iso and subnet and profile):
        return _c("launchTemplate", "unknown", "expected isolated SG, DR subnet or recovery profile not configured")
    if not tpl:
        return _c("launchTemplate", "crit", "no launch template default version", fix["configure"])
    ni = next((n for n in tpl.get("NetworkInterfaces") or [] if n.get("DeviceIndex", 0) == 0), {})
    allowed = {subnet}
    if ((ss or {}).get("replicationDirection") or "").upper() == "FAILBACK" and (inst or {}).get("SubnetId"):
        allowed.add(inst["SubnetId"])
    problems = []
    if sorted(ni.get("Groups") or []) != iso:
        problems.append(f"security groups {','.join(ni.get('Groups') or []) or 'none'}, expected only the isolated SG "
                        "(a drill could boot with network access)")
    if ni.get("SubnetId") not in allowed:
        problems.append(f"subnet {ni.get('SubnetId')}, expected the DR subnet")
    prof = tpl.get("IamInstanceProfile") or {}
    if prof.get("Name") != profile and not str(prof.get("Arn") or "").endswith("/" + profile):
        problems.append(f"instance profile {prof.get('Name') or prof.get('Arn') or 'none'}, expected {profile}")
    if (tpl.get("MetadataOptions") or {}).get("HttpTokens") != "required":
        problems.append("IMDSv2 not required")
    if problems:
        return _c("launchTemplate", "crit", "; ".join(problems), fix["configure"])
    return _c("launchTemplate", "pass", "isolated SG, DR subnet, recovery profile, IMDSv2")


def _launch_config(lc, fix):
    if not lc:
        return _c("launchConfig", "crit", "no DRS launch configuration", fix["configure"])
    if not lc.get("postLaunchEnabled"):
        return _c("launchConfig", "crit", "post-launch actions are disabled: the LUNs would never attach",
                  fix["configure"])
    warns = []
    if lc.get("copyPrivateIp"):
        warns.append("copies the private IP")
    if lc.get("launchDisposition") != "STARTED":
        warns.append(f"launch disposition {lc.get('launchDisposition')}")
    if lc.get("targetInstanceTypeRightSizingMethod") not in (None, "NONE"):
        warns.append(f"right-sizing {lc.get('targetInstanceTypeRightSizingMethod')}")
    if warns:
        return _c("launchConfig", "warn", "; ".join(warns), fix["configure"])
    return _c("launchConfig", "pass", "post-launch enabled, started, no IP copy")


def _post_launch(actions, cfg, fix):
    doc = cfg.get("postLaunchDoc")
    if not doc:
        return _c("postLaunch", "unknown", "expected post-launch document not configured")
    act = next((a for a in actions or [] if a.get("name") == ACTION_NAME), None)
    if act is None:
        return _c("postLaunch", "crit", f"action '{ACTION_NAME}' missing: the LUNs never attach and the "
                                        "reboot-while-isolated guard (L-17) never runs", fix["configure"])
    problems = [p for p, bad in (("inactive", not act.get("active")), ("optional", act.get("optional")),
                                 (f"runs {act.get('actionCode')}, expected {doc}", act.get("actionCode") != doc)) if bad]
    if problems:
        return _c("postLaunch", "crit", "action " + ", ".join(problems), fix["configure"])
    return _c("postLaunch", "pass", f"runs {doc}")


def _server_entry(job, sid):
    return next((x for x in job.get("participatingServers") or [] if sid and x.get("sourceServerID") == sid), None)


# #324: free text from DRS, onboard.sh or the backup test can carry ONTAP messages, names and paths that the hosted
# page's redaction cannot recognise; with cfg["hideFreeText"] (hosted page) it is replaced by where to look.
HIDDEN = "not shown on the hosted page; see the operator's logs"


def drill_outcome(job, sid, now, hide_free_text=False):
    """One DRS drill job for this source server -> (kind, detail, phase):
    kind: running (job open), waiting (job closed at launch, post-launch action not finished), stalled (the action
    never started), failed (detail = the reason), ok. DRS closes the job (COMPLETED, launch LAUNCHED) when the instance
    is launched; the post-launch run has no status until DRS starts it, so a missing status is NOT a failure.
    hide_free_text (#324): DRS's failureReason is replaced by where to look."""
    srv = _server_entry(job, sid) or {}
    launch = srv.get("launchStatus")
    status = srv.get("launchActionsStatus") or {}
    runs = status.get("runs") or []
    if launch in ("FAILED", "TERMINATED"):
        return "failed", f"launch {launch.lower()} (see the DRS job log of {job.get('jobID')})", None
    bad = next((r for r in runs if r.get("status") == "FAILED"), None)
    if bad:
        name = (bad.get("action") or {}).get("name") or ACTION_NAME
        why = bad.get("failureReason") or ("DRS gave no reason: check the AttachLuns automation execution, the "
                                           "guest log group and the SNS alert")
        if hide_free_text and bad.get("failureReason"):
            why = f"DRS's reason is {HIDDEN} (the DRS job log of {job.get('jobID')})"
        return "failed", f"post-launch action '{name}' failed: {why}", None
    if job.get("status") in ("STARTED", "PENDING"):
        phase = ("DRS is converting the replicated disk" if launch == "PENDING" else
                 "launching the drill instance" if launch == "IN_PROGRESS" else
                 "starting the drill")
        if launch == "LAUNCHED":
            phase = "running the post-launch action (attaching the LUNs)" if runs else "finishing the drill"
        return "running", None, phase
    unfinished = [r for r in runs if r.get("status") not in ("SUCCEEDED", "SKIPPED")]
    if launch == "LAUNCHED" and unfinished:
        ended = _time(job.get("endDateTime")) or _time(job.get("creationDateTime"))
        waited = int((now - ended).total_seconds() // 60) if ended else 0
        if any(r.get("status") == "IN_PROGRESS" for r in unfinished):
            return "waiting", None, "running the post-launch action (attaching the LUNs)"
        if waited > POSTLAUNCH_WAIT_MINUTES:
            return "stalled", (f"the post-launch action did not start {waited} min after launch"
                               + ("" if status.get("ssmAgentDiscoveryDatetime") else " (DRS has not found the SSM agent)")), None
        phase = ("DRS is starting the post-launch action" if status.get("ssmAgentDiscoveryDatetime")
                 else "waiting for DRS to find the SSM agent, then it runs the post-launch action")
        return "waiting", None, phase
    return "ok", None, None


def active_drill(jobs, sid, now):
    """The drill for this source server that has started but not finished (job open, or launched and waiting for the
    post-launch action), as {jobId, status, launchStatus, phase, startedAt, elapsedMinutes}, or None."""
    best = None
    for j in jobs or []:
        if j.get("initiatedBy") != "START_DRILL" or not sid or _server_entry(j, sid) is None:
            continue
        started = _time(j.get("creationDateTime"))
        if started is None:
            continue
        elapsed = (now - started).total_seconds()
        kind, _, phase = drill_outcome(j, sid, now)
        if kind not in ("running", "waiting") or elapsed < 0 or elapsed > DRILL_STALE_HOURS * 3600:
            continue
        cur = {"jobId": j.get("jobID"), "status": j.get("status"), "launchStatus": _server_entry(j, sid).get("launchStatus"),
               "phase": phase, "startedAt": j.get("creationDateTime"), "elapsedMinutes": int(elapsed // 60)}
        if best is None or elapsed < best["elapsedMinutes"] * 60:
            best = cur
    return best


def _last_drill(jobs, ss, cfg, now, fix, syncing=False, record=None):
    sid = (ss or {}).get("sourceServerID")
    live = active_drill(jobs, sid, now)
    if live:  # a drill that has started but not finished: not "not drilled", and not the previous result
        eta = DRILL_TYPICAL_MINUTES - live["elapsedMinutes"]
        eta = eta if eta > 0 else None
        text = f"drill in progress: {live['phase']}, {live['elapsedMinutes']} min elapsed" + (
            f", about {eta} min left (usually about {DRILL_TYPICAL_MINUTES} min in all)" if eta else "")
        return _c("lastDrill", "running", text, progress={"pct": None, "etaMinutes": eta, "phase": live["phase"],
                                                          "elapsedMinutes": live["elapsedMinutes"]})
    drills = [j for j in jobs or [] if j.get("initiatedBy") == "START_DRILL" and _time(j.get("creationDateTime"))
              and _server_entry(j, sid) is not None and j.get("status") == "COMPLETED"]
    if not sid or not drills:
        if syncing:  # nothing can be drilled before replication is continuous
            return _c("lastDrill", "pending", "waiting for replication to finish")
        # Never drilled is unproven, not wrong: its own status, no alert. (A drill older than the DRS job window
        # cannot be told apart from none, so it is also shown here.)
        return _c("lastDrill", "untested", "not drilled yet: start the first drill once replication is continuous "
                                           "(no drill in the DRS job history)", fix["drill"])
    last = max(drills, key=lambda j: _time(j["creationDateTime"]))
    age = (now - _time(last["creationDateTime"])).total_seconds()
    kind, detail, phase = drill_outcome(last, sid, now, hide_free_text=bool(cfg.get("hideFreeText")))
    # Lab run 12: DRS's post-launch action only waits for the attach, and the restart that ends DRS's post-launch
    # conversion can end that wait: DRS reports FAILED (or never finishes) although the attach passed. The
    # orchestrator records a passed drill attach in the host record (lastDrill), which then decides.
    noted = (record or {}).get("lastDrill") if isinstance((record or {}).get("lastDrill"), dict) else {}
    attached = bool(last.get("jobID")) and noted.get("jobId") == last.get("jobID") and noted.get("status") == "Success"
    if attached and kind != "ok":
        kind, detail = "ok", None
        drs_note = " (the attach passed; DRS reported its post-launch action as not succeeded)"
    else:
        drs_note = ""
    if kind == "failed":
        return _c("lastDrill", "crit", f"last drill {_age(age)} ago failed: {detail}", fix["drill"])
    if kind == "stalled":
        return _c("lastDrill", "crit", f"drill stalled: {detail}", fix["drill"])
    if kind in ("running", "waiting"):  # #289: open past DRILL_STALE_HOURS (active_drill dropped it): it never finished
        return _c("lastDrill", "crit", f"last drill {_age(age)} ago never finished: still {phase or kind}; check its "
                                       "AttachLuns automation execution, then terminate the instance", fix["drill"])
    if age > float(cfg.get("drillMaxAgeDays", 30)) * 86400:
        return _c("lastDrill", "warn", f"drill overdue: last drill {_age(age)} ago (limit {cfg.get('drillMaxAgeDays', 30)} d)",
                  fix["drill"])
    return _c("lastDrill", "pass", f"succeeded {_age(age)} ago{drs_note}")


# ------------------------------------------------------------------ restore points (#180)
def _no_ladder(rec):
    """Hosts without locked restore points: no record, or snapshotSelection=latest (plain snapshots)."""
    if not rec:
        return _c("ladder", "na", "no host record")
    if rec.get("snapshotSelection") == "latest":
        return _c("ladder", "na", "snapshotSelection=latest: no locked restore points")
    return None


def _ladder(rec, volumes, snapshots, cfg, now, fix):
    skip = _no_ladder(rec)
    if skip:
        return skip
    if not volumes:
        return _c("ladder", "na", "no LUN mapped to the host")
    if len(volumes) > 1:  # #196: ONTAP cannot lock snapshots on consistency-group members
        return _c("ladder", "crit", f"LUNs span volumes {', '.join(volumes)}: no locked restore points are possible "
                                    "(ONTAP cannot lock snapshots in a consistency group, #196) and drills fail "
                                    "closed until the host is on snapshotSelection=latest",
                  fix["latest"])
    drift = rec.get("ladderDrift")
    if isinstance(drift, dict) and drift.get("problems"):  # #202, recorded by the hourly ladder_check
        copies = (rec.get("ladder") or {}).get("copies") or []
        spec = ",".join(f"{c.get('schedule')}:{c.get('count')}:{c.get('retentionHours'):g}" for c in copies
                        if isinstance(c, dict) and isinstance(c.get("retentionHours"), (int, float)))
        since = _time(drift.get("since"))
        when = f" for {_age((now - since).total_seconds())}" if since else ""
        # #222: onboarding refuses a policy copy over the cap or with an unreadable retention, so say so first.
        blocking = any("longer than lock_max_hours" in str(p) or "unreadable" in str(p) for p in drift["problems"])
        first = (". Shorten or fix that retention on ONTAP first: onboarding refuses a policy copy over "
                 "lock_max_hours" if blocking else "")
        return _c("ladder", "crit", f"ladder weakened{when}: {'; '.join(map(str, drift['problems']))}. New snapshots "
                                    f"are weaker or missing; existing locks are unchanged{first}",
                  fix["onboard"] + (f" --ladder {spec}" if spec else ""))
    if snapshots is None or any(snapshots.get(v) is None for v in volumes):
        return _c("ladder", "unknown", "could not read the snapshots")
    stale_h = float(cfg.get("ladderStaleHours", LADDER_STALE_HOURS))
    none, stale, ages = [], [], []
    for vol in volumes:
        locked = [_time(s.get("create_time")) for s in snapshots[vol]
                  if isinstance(s, dict) and (_time(s.get("snaplock_expiry_time")) or now) > now and _time(s.get("create_time"))]
        if not locked:
            none.append(vol)
            continue
        age = (now - max(locked)).total_seconds()
        ages.append(age)
        if age > stale_h * 3600:
            stale.append(f"{vol} ({_age(age)} ago)")
    if none:
        return _c("ladder", "crit", f"no locked snapshot on {', '.join(none)}: nothing to restore from if a LUN is "
                                    "damaged", fix["onboard"])
    if stale:
        return _c("ladder", "warn", f"newest locked snapshot older than {stale_h:g} h on {', '.join(stale)}: the "
                                    "snapshot ladder has stopped", fix["onboard"])
    return _c("ladder", "pass", f"newest locked snapshot {_age(max(ages))} ago or less on {len(volumes)} "
                                f"volume{'s' if len(volumes) != 1 else ''}")


def _verified(rec, cfg, now, fix):
    if not rec:
        return _c("verified", "na", "no host record")
    if rec.get("snapshotSelection") == "latest":
        return _c("verified", "na", "snapshotSelection=latest: no locked restore points")
    lvg = rec.get("lastVerifiedGood")
    if not isinstance(lvg, dict) or not lvg.get("snapshot"):
        return _c("verified", "untested", "no drill has verified a locked restore point yet", fix["drill"])
    until = _time(lvg.get("lockUntil"))
    snap = lvg["snapshot"]
    verified = _time(lvg.get("verifiedAt"))
    when = f", verified {_age((now - verified).total_seconds())} ago" if verified else ""
    if until is None:
        return _c("verified", "crit", f"{snap}: lock time unreadable ({lvg.get('lockUntil')!r})", fix["drill"])
    left = (until - now).total_seconds()
    if left <= 0:
        return _c("verified", "crit", f"{snap}: lock ran out {_age(-left)} ago{when}; drill again to verify a "
                                      "locked restore point", fix["drill"])
    if left < float(cfg.get("verifiedWarnHours", VERIFIED_WARN_HOURS)) * 3600:
        return _c("verified", "warn", f"{snap}: lock runs out in {_age(left)}{when}; drill again to renew it", fix["drill"])
    return _c("verified", "pass", f"{snap}{when}, locked for another {_age(left)}")


def _backup(volumes, tests, cfg, now, fix):
    if tests is None:
        return _c("backup", "unknown", "could not read the backup restore test records")
    have = {v: tests.get(v) for v in volumes or [] if tests.get(v) is not None}
    if not have:
        return _c("backup", "na", "no AWS Backup restore test recorded (optional backup module)")
    max_days = float(cfg.get("backupTestMaxAgeDays", BACKUP_TEST_MAX_AGE_DAYS))
    problems, ages = [], []
    for vol in volumes:
        t = have.get(vol)
        if t is None:
            problems.append(f"{vol}: never tested")
            continue
        at = _time(t.get("restoredAt")) if isinstance(t, dict) else None
        if at is None:
            problems.append(f"{vol}: unreadable record")
        elif t.get("result") != "pass":
            reason = None if cfg.get("hideFreeText") else t.get("reason")  # #324: the script's free text
            problems.append(f"{vol}: last test failed ({reason or t.get('result')})")
        elif (now - at).total_seconds() > max_days * 86400:
            problems.append(f"{vol}: last test {_age((now - at).total_seconds())} ago (limit {max_days:g} d)")
        else:
            ages.append((now - at).total_seconds())
    if problems:
        return _c("backup", "warn", "; ".join(problems), fix["backup"])
    return _c("backup", "pass", f"restored and checked {_age(max(ages))} ago or less")


def _anomaly(rec):
    if not rec:
        return _c("anomaly", "na", "no host record")
    a = rec.get("anomaly")
    if not a:
        return _c("anomaly", "pass", "none")
    a = a if isinstance(a, dict) else {}
    what = " ".join(x for x in (
        f"on {a['volume']}:" if a.get("volume") else "",
        str(a.get("signal") or a.get("reason") or "no signal recorded"),
        f"({a['pct']} %/h)" if isinstance(a.get("pct"), (int, float)) else "") if x)
    return _c("anomaly", "crit", f"anomaly since {a.get('since') or '?'} {what}; drills and restores pick a snapshot "
                                 "from before it",
              "check the host, then clear it: Lambda action clear_anomaly with hostname, confirmHostname and reason")


# ------------------------------------------------------------------ evaluate
def evaluate(inp, cfg, now):
    host = str(inp.get("host") or "?").upper()
    prog, ss, inst, rec = inp.get("progress"), inp.get("sourceServer"), inp.get("productionInstance"), inp.get("record")
    unknown = set(inp.get("unknown") or ())
    failed_over = inp.get("drState") in ("recovered", "failback")

    stale = False
    if prog and prog.get("status") == "running":
        upd = _time(prog.get("updatedAt"))
        stale = upd is None or (now - upd).total_seconds() > float(cfg.get("progressStaleHours", 2)) * 3600
    onboarding = bool(prog and prog.get("status") == "running" and not stale)

    iid = (inst or {}).get("InstanceId") or (rec or {}).get("instanceId") or (prog or {}).get("instanceId") or "<instance-id>"
    env = f"DRS_FSXN_HOST={host} DRS_FSXN_SRC={iid}"
    # #245: with several file systems on one orchestrator these scripts refuse a command that names none
    be = f" --backend {cfg['registryName']}" if cfg.get("registryName") else ""
    fix = {"configure": f"{env} scripts/configure-drs.sh", "install": f"{env} scripts/install-drs-agent.sh {iid} {host}",
           "drill": f"{env} scripts/drs-test.sh drill",
           "onboard": f"scripts/onboard.sh{be} --instance-id {iid} --hostname {host} --iqn "
                      f"{(rec or {}).get('iqn') or '<iqn>'}",
           "tag": f"aws ec2 create-tags --resources {iid} --tags Key={TAG_KEY},Value={host}",
           "backup": f"scripts/backup-restore-test.sh{be} --volume-id <fsvol-id> --yes",
           "latest": f"{env} scripts/drs-test.sh{be} settings '{{\"snapshotSelection\":\"latest\"}}' (or move the "
                     "LUNs into one volume and onboard again)"}

    builders = {
        "preflight": lambda: _preflight(prog),
        "agent": lambda: _agent(ss, fix, inp.get("replicationConfig")),
        "replication": lambda: _replication(ss, now),
        "tag": lambda: _tag(host, inst, fix),
        "record": lambda: _record(rec, ss, inst, failed_over, fix),
        "launchTemplate": lambda: _launch_template(inp.get("launchTemplate"), ss, inst, cfg, fix),
        "launchConfig": lambda: _launch_config(inp.get("launchConfig"), fix),
        "postLaunch": lambda: _post_launch(inp.get("launchActions"), cfg, fix),
        "lastDrill": lambda: _last_drill(inp.get("drillJobs"), ss, cfg, now, fix, syncing=any(
            c["id"] == "replication" and c["status"] == "running" for c in checks), record=rec),
        "ladder": lambda: _ladder(rec, inp.get("volumes"), inp.get("snapshots"), cfg, now, fix),
        "verified": lambda: _verified(rec, cfg, now, fix),
        "backup": lambda: _backup(inp.get("volumes"), inp.get("backupTests"), cfg, now, fix),
        "anomaly": lambda: _anomaly(rec),
    }
    # A running record (live or stale) means later steps have not run: pending, not failures.
    running = bool(prog and prog.get("status") == "running")
    step = prog.get("step") if running and isinstance(prog.get("step"), int) else None
    stale_text = ""
    if stale:
        upd = _time((prog or {}).get("updatedAt"))
        stale_text = (f"onboard.sh stopped reporting at step {step} ({prog.get('stepName')}), last update "
                      f"{_age((now - upd).total_seconds()) if upd else '?'} ago")
    checks = []
    for cid in CHECK_IDS:
        if failed_over and cid == "lastDrill":
            # lab run 12: DRS keeps one launched instance per source server, so a drill would terminate the
            # recovery instance that runs production now
            checks.append(_c(cid, "na", "host is failed over: no drill until failback (DRS would terminate the "
                                        "recovery instance when it launches the drill)"))
        elif failed_over and cid in _NA_FAILED_OVER:
            checks.append(_c(cid, "na", "host is failed over"))
        elif step is not None and _STEP[cid] > step:
            checks.append(_c(cid, "pending", "waiting for onboarding"))
        elif step is not None and _STEP[cid] == step:
            checks.append(_c(cid, "warn", stale_text) if stale
                          else _c(cid, "running", f"onboard.sh step {step}/4 in progress"))
        elif cid in unknown:
            checks.append(_c(cid, "unknown", f"could not read the {LABELS[cid].lower()}"))
        else:
            checks.append(builders[cid]())

    statuses = {c["status"] for c in checks}
    if failed_over:
        state = "failed-over"
    elif prog and prog.get("status") == "failed":
        state = "failed"
    elif onboarding:
        state = "onboarding"
    elif stale and "crit" not in statuses:
        state = "warn"
    elif "crit" in statuses:
        state = "drift"
    elif any(c["id"] == "replication" and c["status"] == "running" for c in checks):
        state = "syncing"  # replication still initial-syncing or catching up: expected, not a warning
    elif "running" in statuses:  # a drill that has started but not finished
        state = "drilling"
    elif statuses & {"warn", "unknown"}:
        state = "warn"
    elif "untested" in statuses:  # everything is configured correctly, but no drill has proven it yet
        state = "untested"
    else:
        state = "ready"

    progress = None
    if prog:
        progress = {k: prog.get(k) for k in ("status", "step", "stepName", "startedAt", "updatedAt", "error")}
        progress["stale"] = stale
        if cfg.get("hideFreeText") and progress.get("error"):  # #324: onboard.sh's die text (up to 300 characters)
            progress["error"] = f"onboard.sh failed; the message is {HIDDEN} (the onboard.sh output)"
    return {"state": state, "checks": checks, "progress": progress}
