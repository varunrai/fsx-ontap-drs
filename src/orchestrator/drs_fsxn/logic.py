"""Pure decision logic: drill/recovery detection, resource naming and safety guards.

Nothing in this module talks to AWS or ONTAP, so every rule here is unit-testable.
"""

import re
import time
from datetime import datetime, timedelta, timezone

UTC_TZ = timezone.utc

DRILL = "drill"
RECOVERY = "recovery"
NOOP = "noop"

DRILL_PREFIX = "drl_"
DRILL_MARKER = "drs-fsxn-drill"

# #180: locked restore points
LADDER_PREFIX = "drsfsxn_"
LADDER_POLICY = "drsfsxn_ladder"
LOCK_FIELD = "snaplock_expiry_time"  # ONTAP REST snapshot field holding the lock expiry
# Cron schedules every ONTAP cluster has by default; the ladder uses only these, so it never creates schedules.
LADDER_SCHEDULES = ("5min", "8hour", "hourly", "daily", "weekly")
# How a drill picks the snapshot it clones (host record snapshotSelection / Automation parameter).
SELECTIONS = ("newestLocked", "matchDrsPit", "lastVerifiedGood", "latest")
DEFAULT_SELECTION = "newestLocked"
# #196: ONTAP refuses snapshot locking on a volume in a consistency group (code 918636), so a host whose LUNs span
# volumes cannot have locked restore points; it keeps consistency-group snapshots (G-09) with snapshotSelection=latest.
ONE_VOLUME = ("locked restore points need all of the host's LUNs in one volume: ONTAP cannot lock snapshots on "
              "volumes in a consistency group (#196). Move the LUNs into one volume, or onboard with --no-ladder "
              "and snapshotSelection=latest (consistency-group snapshots, not locked; the AWS Backup copy still applies)")

RECOVERY_INITIATORS = {"START_RECOVERY", "FAILBACK"}

# #125: the backend (file system) a host record without a "backend" key belongs to.
DEFAULT_BACKEND = "default"


def record_backend(record):
    """#125: the backend a host record belongs to."""
    return (record or {}).get("backend") or DEFAULT_BACKEND

# EC2 instance states, as the orchestrator groups them.
GONE_STATES = ("terminated", "not-found")
STOPPED_STATES = ("stopped", "shutting-down", "terminated", "not-found")  # cannot carry I/O any more
GOING_DOWN_STATES = ("stopping", "stopped", "shutting-down", "terminated")

MAX_VOLUME_NAME_LENGTH = 203  # ONTAP limit for a volume name


class FailClosed(Exception):
    """Raised when it is not provably safe to continue. Production must not be touched."""


class SafetyError(Exception):
    """Raised when an operation would modify a resource this solution does not own."""


# ------------------------------------------------------------------ mode
def decide_mode(is_drill, initiated_by, override="auto"):
    """Return (mode, reason). Raise FailClosed when signals are missing or disagree.

    is_drill      -- RecoveryInstance.isDrill (True/False/None if unavailable)
    initiated_by  -- Job.initiatedBy (str/None if unavailable)
    override      -- 'auto' | 'drill' | 'recovery' (operator break-glass)
    """
    override = (override or "auto").lower()
    if override not in ("auto", DRILL, RECOVERY):
        raise FailClosed(f"invalid mode override '{override}'")

    if is_drill is None or initiated_by is None:
        if override == "auto":
            raise FailClosed(
                f"cannot determine launch type (isDrill={is_drill}, initiatedBy={initiated_by}); "
                "re-run with an explicit mode override after manual verification"
            )
        allowed = _mode_allowed_by_signals(is_drill, initiated_by)
        if allowed is not None and override != allowed:
            raise FailClosed(
                f"override '{override}' contradicts the available DRS signal "
                f"(isDrill={is_drill}, initiatedBy={initiated_by})")
        return override, f"operator override '{override}' (DRS signals unavailable)"

    if initiated_by == "DIAGNOSTIC":
        detected = NOOP
    elif is_drill is True and initiated_by == "START_DRILL":
        detected = DRILL
    elif is_drill is False and initiated_by in RECOVERY_INITIATORS:
        detected = RECOVERY
    else:
        raise FailClosed(f"DRS signals disagree: isDrill={is_drill}, initiatedBy={initiated_by}")

    if override != "auto" and override != detected:
        raise FailClosed(f"override '{override}' contradicts detected mode '{detected}'")
    return detected, f"isDrill={is_drill}, initiatedBy={initiated_by}"


def _mode_allowed_by_signals(is_drill, initiated_by):
    """The one mode a partial DRS signal permits, or None when the signal present does not constrain it."""
    if is_drill is True or initiated_by == "START_DRILL":
        return DRILL
    if is_drill is False or initiated_by in RECOVERY_INITIATORS:
        return RECOVERY
    if initiated_by == "DIAGNOSTIC":
        return NOOP  # neither a drill nor a recovery override is acceptable
    return None


# ---------------------------------------------------------------- naming
def validate_instance_id(instance_id):
    """Raise ValueError unless this is an EC2 instance id."""
    if not re.fullmatch(r"i-[0-9a-f]{8,17}", instance_id or ""):
        raise ValueError(f"invalid EC2 instance id '{instance_id}'")


def _instance_suffix(instance_id):
    validate_instance_id(instance_id)
    return instance_id[2:]


def drill_tag(instance_id):
    """Common name for the drill igroup and the drill snapshot."""
    return DRILL_PREFIX + _instance_suffix(instance_id)


def instance_id_from_tag(tag):
    """Inverse of drill_tag: the instance id a drill igroup/snapshot name stands for."""
    return "i-" + tag[len(DRILL_PREFIX):]


def clone_name(instance_id, parent_volume):
    return f"{drill_tag(instance_id)}_{parent_volume}"[:MAX_VOLUME_NAME_LENGTH]


def drill_iqn(instance_id):
    return f"iqn.1991-05.com.microsoft:drill-{_instance_suffix(instance_id)}"


def recovery_iqn(hostname, instance_id):
    """Unique IQN per recovery instance; rotating it in the igroup fences the old host."""
    host = re.sub(r"[^a-z0-9-]", "-", (hostname or "").lower()).strip("-") or "host"
    return f"iqn.1991-05.com.microsoft:{host}-{_instance_suffix(instance_id)}"


def is_instance_iqn(iqn, instance_id):
    """#276: True for an IQN the orchestrator assigns to this instance only (its drill or recovery IQN). Sessions
    under such an IQN can be shut down without reaching any other machine."""
    iqn = (iqn or "").lower()
    return iqn.startswith("iqn.1991-05.com.microsoft:") and iqn.endswith(f"-{_instance_suffix(instance_id)}")


def clone_lun_path(parent_lun_path, parent_volume, clone_volume):
    prefix = f"/vol/{parent_volume}/"
    if not parent_lun_path.startswith(prefix):
        raise ValueError(f"LUN {parent_lun_path} is not in volume {parent_volume}")
    return f"/vol/{clone_volume}/" + parent_lun_path[len(prefix):]


def drill_comment(instance_id, job_id, hostname, ttl_hours, now=None):
    expires = int((now or time.time()) + ttl_hours * 3600)
    return f"{DRILL_MARKER} instance={instance_id} job={job_id} host={hostname} expires={expires}"


def parse_drill_comment(comment):
    if not comment or DRILL_MARKER not in comment:
        return None
    return dict(re.findall(r"(\w+)=(\S+)", comment))


def lun_volume(lun):
    """Name of the volume a LUN record lives in."""
    return lun["location"]["volume"]["name"]


def dig(record, *keys):
    """A value nested in an ONTAP or AWS record, or None when any level is missing or empty.

    dig(vol, "clone", "parent_volume", "name") is ((vol.get("clone") or {}).get("parent_volume") or {}).get("name").
    """
    value = record
    for key in keys:
        value = (value or {}).get(key)
    return value


# ---------------------------------------------------------------- guards
def assert_drill_owned_volume(volume, instance_id=None):
    """Only FlexClones named drl_* with our marker comment may be deleted."""
    name = volume.get("name", "")
    meta = parse_drill_comment(volume.get("comment"))
    if not name.startswith(DRILL_PREFIX) or meta is None:
        raise SafetyError(f"refusing to modify volume '{name}': not a drill clone")
    if not (volume.get("clone") or {}).get("is_flexclone"):
        raise SafetyError(f"refusing to modify volume '{name}': not a FlexClone")
    if instance_id and meta.get("instance") != instance_id:
        raise SafetyError(f"volume '{name}' belongs to {meta.get('instance')}, not {instance_id}")


def assert_drill_owned_name(name, instance_id):
    if name != drill_tag(instance_id):
        raise SafetyError(f"refusing to modify '{name}': expected '{drill_tag(instance_id)}'")


def sessions_from_ips(sessions, ips):
    """iSCSI sessions whose connections originate from any of the given IPs."""
    ips = set(ips or [])
    hits = []
    for s in sessions:
        for c in s.get("connections", []) or []:
            # ONTAP REST: connections[].initiator_address.address (verified in the lab)
            if (c.get("initiator_address") or {}).get("address") in ips:
                hits.append(s)
                break
    return hits


def unexpected_sessions(sessions, ips, allowed_iqns):
    """Sessions from this instance's IPs using an IQN other than the one(s) the orchestrator assigned.

    A retry legitimately finds sessions with the assigned IQN; anything else means the instance
    logged in with an identity we did not give it (G-01).
    """
    allowed = {i.lower() for i in allowed_iqns}
    return [s for s in sessions_from_ips(sessions, ips)
            if (s.get("initiator") or {}).get("name", "").lower() not in allowed]


def sessions_for_iqn(sessions, iqn):
    return [s for s in sessions if (s.get("initiator") or {}).get("name", "").lower() == (iqn or "").lower()]


def parse_iso(value):
    """datetime from ISO 8601 text, also with a trailing Z. ValueError when unreadable; naive when it has no offset."""
    v = value.replace("Z", "+00:00")
    return datetime.fromisoformat(v)


# ------------------------------------------------------------ lock rules (#180)
def _lock_value(snapshot):
    """(present, expiry): whether the snapshot carries a lock field, and its parsed time (None if unparsable)."""
    raw = (snapshot or {}).get(LOCK_FIELD)
    if raw in (None, ""):
        return False, None
    try:
        value = parse_iso(str(raw))
    except ValueError:
        return True, None
    return True, (value if value.tzinfo is not None else None)  # no offset: the time is ambiguous, so unreadable


def lock_expiry(snapshot):
    """The snapshot's lock expiry as an aware datetime, or None (no lock field, or unparsable)."""
    return _lock_value(snapshot)[1]


def is_locked(snapshot, now):
    """True only for a readable lock that has not expired: only such a snapshot counts as a locked restore point."""
    expiry = lock_expiry(snapshot)
    return expiry is not None and expiry > now


def never_locked(snapshot):
    """True when the snapshot carries no lock field at all (not merely an expired lock)."""
    return not _lock_value(snapshot)[0]


def may_delete(snapshot, now):
    """False for a locked snapshot and for one whose lock field cannot be read (assume locked: never delete)."""
    present, expiry = _lock_value(snapshot)
    return not present or (expiry is not None and expiry <= now)


def capped_expiry(now, requested_seconds, cap_hours):
    """(expiry, clipped): now + requested, never beyond now + cap. Every lock this code sets goes through here."""
    requested = now + timedelta(seconds=max(0, int(requested_seconds)))
    cap = now + timedelta(hours=cap_hours)
    return (cap, True) if requested > cap else (requested, False)


def growth_rate(prev_used, cur_used, volume_size, hours):
    """Snapshot space growth in percent of the volume per hour; None when it cannot be computed."""
    if not hours or hours <= 0 or not volume_size or volume_size <= 0:
        return None
    return (cur_used - prev_used) / volume_size * 100 / hours


def growth_anomaly(prev_used, cur_used, volume_size, hours, pct):
    """#180: snapshots grew by at least pct percent of the volume per hour (ransomware rewriting blocks shows here)."""
    rate = growth_rate(prev_used, cur_used, volume_size, hours)
    return rate is not None and rate >= pct


def iso_utc(value):
    """ISO 8601 text ONTAP accepts for a time (UTC, seconds)."""
    return value.astimezone(UTC_TZ).strftime("%Y-%m-%dT%H:%M:%SZ")


_DURATION = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$")


def duration_hours(text):
    """Hours in an ISO 8601 duration such as PT24H or P7D (ONTAP retention_period); None if unreadable."""
    m = _DURATION.match(text or "")
    if not m or not any(m.groups()):
        return None
    d, h, mi, se = (int(g or 0) for g in m.groups())
    return d * 24 + h + mi / 60 + se / 3600


def hours_duration(hours):
    """ISO 8601 duration for whole hours, as ONTAP takes it for retention_period."""
    return f"PT{int(hours)}H"


# #202: how often each ONTAP schedule the ladder may use takes a snapshot, in hours.
SCHEDULE_HOURS = {"5min": 5 / 60, "8hour": 8, "hourly": 1, "daily": 24, "weekly": 168}

# A ladder whose newest locked snapshot is older than twice its shortest interval has stopped; never less than 1 h,
# because ladder_check runs hourly and a 5-minute ladder would otherwise flap.
LADDER_STALL_FLOOR_HOURS = 1


def ladder_baseline(policy_copies):
    """#202: the host's ladder as [{"schedule", "count", "retentionHours"}], from ONTAP policy copies."""
    out = []
    for copy in policy_copies or []:
        name = dig(copy, "schedule", "name")
        if name:
            out.append({"schedule": name, "count": int(copy.get("count") or 0),
                        "retentionHours": duration_hours(copy.get("retention_period"))})
    return out


def ladder_drift_problems(policy, baseline, volume, snapshots, now, lock_max_hours):
    """#202: why the ladder no longer gives the host what it was onboarded with. [] when it still does.

    policy     the shared ONTAP snapshot policy LADDER_POLICY, or None when it is gone
    baseline   the host's ladder (ladder_baseline shape): every copy must still be there, at least as strong
    volume     the host's volume with snapshot_policy and snapshot_locking_enabled
    snapshots  the volume's LADDER_PREFIX* snapshots
    """
    problems = []
    if policy is None:
        problems.append(f"snapshot policy {LADDER_POLICY} is missing")
    else:
        if policy.get("enabled") is False:
            problems.append(f"snapshot policy {LADDER_POLICY} is disabled")
        copies = {dig(c, "schedule", "name"): c for c in policy.get("copies") or []}
        for want in baseline or []:
            name, copy = want["schedule"], copies.get(want["schedule"])
            if copy is None:
                problems.append(f"{name}: missing from {LADDER_POLICY}")
                continue
            count = int(copy.get("count") or 0)
            if count < want["count"]:
                problems.append(f"{name}: count {count}, baseline {want['count']}")
            hours = duration_hours(copy.get("retention_period"))
            if hours is None:
                problems.append(f"{name}: retention {copy.get('retention_period')!r} unreadable")
            elif want.get("retentionHours") is not None and hours < want["retentionHours"]:
                problems.append(f"{name}: retention {hours:g} h, baseline {want['retentionHours']:g} h")
        wanted = {want["schedule"] for want in baseline or []}
        for name, copy in copies.items():  # owner rule: no lock may outlive the cap, whichever host asked for it
            retention = copy.get("retention_period")
            hours = duration_hours(retention)
            if hours is None and retention and name not in wanted:  # baseline copies are reported above
                # It could be longer than the cap; _check_policy_within_cap refuses it the same way (#222).
                problems.append(f"{name}: retention {retention!r} unreadable")
            elif hours is not None and hours > lock_max_hours:
                problems.append(f"{name}: retention {hours:g} h, longer than lock_max_hours {lock_max_hours:g}")

    vol = volume.get("name")
    current = dig(volume, "snapshot_policy", "name")
    if current != LADDER_POLICY:
        problems.append(f"volume {vol} is not on {LADDER_POLICY} (policy {current or 'none'})")
    if volume.get("snapshot_locking_enabled") is not True:
        problems.append(f"volume {vol}: snapshot locking off")

    # Is the ladder still taking snapshots? Judged on the newest ladder snapshot whether or not its lock still runs:
    # a retention shorter than the interval (daily:7:12) leaves hours with no running lock while the ladder works.
    # The text carries no age, so the same stall stays the same problem from one hourly run to the next.
    intervals = [SCHEDULE_HOURS[w["schedule"]] for w in baseline or [] if w.get("schedule") in SCHEDULE_HOURS]
    if intervals:
        limit = max(2 * min(intervals), LADDER_STALL_FLOOR_HOURS)
        created = [parse_iso(sn["create_time"]) for sn in snapshots or []
                   if sn.get("name", "").startswith(LADDER_PREFIX) and sn.get("create_time")]
        if not created or (now - max(created)).total_seconds() / 3600 > limit:
            problems.append(f"volume {vol}: no ladder snapshot within {limit:g} h")
    return problems


def pick_locked_snapshot(snapshots_by_volume, now, not_after=None, before=None):
    """#180: newest snapshot name present on every volume and locked on every volume. Drill snapshots (drl_*) never
    count. None when there is no such restore point.

    not_after  created at or before it (the DRS point in time, G-12)
    before     created strictly before it (an anomaly's `since`: a snapshot taken at that moment may hold damage,
               and _mark_verified would refuse it, #222)

    Several volumes only share a name when ONTAP took the snapshot for the whole consistency group, so a common
    name is what makes the clones of several volumes consistent (G-09).
    """
    if not snapshots_by_volume:
        return None
    common = None
    for snaps in snapshots_by_volume.values():
        eligible = {}
        for s in snaps:
            if s["name"].startswith(DRILL_PREFIX) or not is_locked(s, now):
                continue
            created = parse_iso(s["create_time"])
            if (not_after is None or created <= not_after) and (before is None or created < before):
                eligible[s["name"]] = created
        common = eligible if common is None else {k: v for k, v in common.items() if k in eligible}
    if not common:
        return None
    return max(common.items(), key=lambda kv: kv[1])[0]
