"""Existing-server preflight: pure evaluation of gathered facts.

evaluate(facts) is total and side-effect free; scripts/preflight.sh gathers facts
and pipes them as JSON to `python3 -m onboarding.preflight`.
"""
import json
import sys
from collections import namedtuple

Check = namedtuple("Check", "name status detail")

MULTI_AZ = ("MULTI_AZ_1", "MULTI_AZ_2")
MANUAL = "install the DRS agent manually (see docs) and re-run once the host is reachable"
MPIO_FIX = ("run on the host: Install-WindowsFeature Multipath-IO (reboot), then "
            "Enable-MSDSMAutomaticClaim -BusType iSCSI -Confirm:$false")
IQN_FIX = ("host IQN not determined; start the Microsoft iSCSI service on the host "
           "(Set-Service MSiSCSI -StartupType Automatic; Start-Service MSiSCSI) or pass --iqn")
SESSIONS_PER_LIF = 2


def _bad(name, what):
    return Check(name, "warn", f"{what} had an unexpected type; verify manually")


def _is_opt(v, t):
    return v is None or isinstance(v, t)


def _unknown(name, what):
    return Check(name, "warn", f"{what} not determined; verify manually")


def evaluate(facts):
    f = facts if isinstance(facts, dict) else {}
    out = []

    dt = f.get("fsx_deployment_type")
    if dt is not None and not isinstance(dt, str):
        out.append(Check("fsx_multi_az", "fail", f"deployment type {dt!r} is not a string; Multi-AZ is mandatory"))
    elif dt in MULTI_AZ:
        out.append(Check("fsx_multi_az", "pass", dt))
    elif dt:
        out.append(Check("fsx_multi_az", "fail", f"{dt} is not Multi-AZ; Multi-AZ is mandatory"))
    else:
        out.append(Check("fsx_multi_az", "fail", "deployment type could not be determined; Multi-AZ is mandatory"))

    if not isinstance(f.get("ssm_online", False), bool):
        out.append(_bad("ssm_online", "SSM state"))
    elif f.get("ssm_online") is True:
        out.append(Check("ssm_online", "pass", "instance is online in SSM"))
    else:
        out.append(Check("ssm_online", "warn", "instance not online in SSM; " + MANUAL))

    mpio = f.get("mpio_claimed")
    if not _is_opt(mpio, bool):
        out.append(_bad("mpio_claimed", "MPIO state"))
    elif mpio is True:
        out.append(Check("mpio_claimed", "pass", "MPIO claims iSCSI devices"))
    elif mpio is False:
        out.append(Check("mpio_claimed", "fail", f"MPIO is not claiming iSCSI devices; {MPIO_FIX}"))
    else:
        out.append(_unknown("mpio_claimed", "MPIO state"))

    # #279: host_iqn is the IQN onboarding will register (--iqn, or the one read from the host); host_iqn_actual is
    # the one read from the host over SSM. A given IQN that is another server's would later fence that server.
    iqn, actual = f.get("host_iqn"), f.get("host_iqn_actual")
    if not _is_opt(iqn, str) or not _is_opt(actual, str):
        out.append(_bad("host_iqn", "host IQN"))
    elif not iqn:
        out.append(Check("host_iqn", "warn", IQN_FIX))
    elif actual and iqn.strip().lower() != actual.strip().lower():
        out.append(Check("host_iqn", "fail", f"--iqn {iqn} is not this host's IQN: the host reports {actual}. "
                                             "Registering another server's IQN would let a recovery of this host "
                                             "fence that server; pass the host's own IQN"))
    elif actual:
        out.append(Check("host_iqn", "pass", f"{iqn} (read from the host)"))
    else:
        out.append(Check("host_iqn", "warn", f"{iqn} could not be compared with the host's own IQN (not readable "
                                             "over SSM); check it on the host with "
                                             "(Get-InitiatorPort | ? ConnectionType -eq 'iSCSI').NodeAddress"))

    luns = f.get("igroup_lun_count")
    if luns is not None and (isinstance(luns, bool) or not isinstance(luns, int)):
        out.append(_bad("igroup_luns", "LUN count"))
    elif luns is None:
        out.append(_unknown("igroup_luns", "LUN mappings for the host IQN"))
    elif luns > 0:
        out.append(Check("igroup_luns", "pass", f"{luns} LUN(s) mapped to the host IQN"))
    else:
        out.append(Check("igroup_luns", "fail", "no LUNs mapped to the host IQN"))

    vols = f.get("volume_names")
    cg = f.get("consistency_group")
    if isinstance(cg, str):
        cg = cg.strip()  # whitespace only is not a consistency group
    cg_err = f.get("consistency_group_error")
    if isinstance(cg_err, str) and cg_err.strip():
        out.append(Check("consistency_group", "fail", cg_err.strip()))
    elif not _is_opt(cg, str) or not (vols is None or (isinstance(vols, list) and all(isinstance(v, str) for v in vols))):
        out.append(_bad("consistency_group", "volume names or consistency group"))
    elif vols is None:
        out.append(_unknown("consistency_group", "volume layout"))
    elif len(vols) > 1 and not cg:
        out.append(Check("consistency_group", "fail",
                         f"{len(vols)} volumes but no consistency group; crash-consistent replication needs one"))
    else:
        out.append(Check("consistency_group", "pass", cg or "single volume, no consistency group needed"))

    lifs = f.get("lif_reachable")
    if lifs is not None and not (isinstance(lifs, list) and all(isinstance(x, bool) for x in lifs)):
        out.append(_bad("lif_reachable", "LIF reachability"))
    elif not lifs:
        out.append(_unknown("lif_reachable", "iSCSI LIF reachability"))
    elif all(lifs):
        out.append(Check("lif_reachable", "pass", f"{len(lifs)} LIF(s) reachable on 3260"))
    else:
        out.append(Check("lif_reachable", "fail", f"{lifs.count(False)} of {len(lifs)} iSCSI LIF(s) unreachable"))

    sess = f.get("iscsi_sessions")  # connections per target address on the host, e.g. [2, 2]
    if sess is not None and not (isinstance(sess, list) and all(isinstance(x, int) and not isinstance(x, bool) for x in sess)):
        out.append(_bad("iscsi_sessions", "iSCSI session counts"))
    elif sess is None:
        out.append(_unknown("iscsi_sessions", "iSCSI sessions"))
    elif not sess:
        out.append(Check("iscsi_sessions", "warn", "the host has no iSCSI sessions; log in before onboarding"))
    elif min(sess) < SESSIONS_PER_LIF or (isinstance(lifs, list) and lifs and len(sess) < len(lifs)):
        out.append(Check("iscsi_sessions", "warn",
                         f"sessions per LIF {sess}; the design expects {SESSIONS_PER_LIF} to every LIF "
                         f"(log in again with -InitiatorPortalAddress set to the host IP, see onboarding.md)"))
    else:
        out.append(Check("iscsi_sessions", "pass", f"sessions per LIF {sess}"))

    st = f.get("drs_agent_state")
    if not _is_opt(st, str):
        out.append(_bad("drs_agent", "DRS agent state"))
    elif st == "CONTINUOUS":
        out.append(Check("drs_agent", "pass", st))
    elif st in ("DISCONNECTED", "STALLED"):
        out.append(Check("drs_agent", "fail", f"replication state {st}"))
    elif st:
        out.append(Check("drs_agent", "warn", f"replication state {st}; wait for CONTINUOUS"))
    else:
        out.append(Check("drs_agent", "warn", "DRS agent state not determined; " + MANUAL))
    return out


def ok(checks):
    return not any(c.status == "fail" for c in checks)


def summary(checks):
    """Closing lines. Warnings are unverified checks; they never change the exit code (exit 0 unless a FAIL)."""
    unverified = sum(c.status == "warn" for c in checks)
    lines = []
    if unverified:
        lines.append(f"{unverified} check(s) unverified (WARN): verify them manually before onboarding")
    if not any(c.status == "pass" for c in checks):
        lines.append("no check could be verified: this result is NOT a success")
    return lines


def to_json(checks):
    """Machine-readable result for onboard.sh's progress record: overall result plus [name, STATUS, detail]."""
    statuses = {c.status for c in checks}
    result = "fail" if "fail" in statuses else "warn" if "warn" in statuses else "pass"
    return {"result": result, "checks": [[c.name, c.status.upper(), str(c.detail)[:120]] for c in checks]}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    json_out = argv[argv.index("--json-out") + 1] if "--json-out" in argv[:-1] else None
    checks = evaluate(json.load(sys.stdin))
    w = max(len(c.name) for c in checks)
    for c in checks:
        print(f"{c.name:<{w}}  {c.status.upper():<4}  {c.detail}")
    for line in summary(checks):
        print(line)
    if json_out:
        with open(json_out, "w") as f:
            json.dump(to_json(checks), f)
    return 0 if ok(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
