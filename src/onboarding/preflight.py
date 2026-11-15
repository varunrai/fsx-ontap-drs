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


def _unknown(name, what):
    return Check(name, "warn", f"{what} not determined; verify manually")


def evaluate(facts):
    f = facts or {}
    out = []

    dt = f.get("fsx_deployment_type")
    if dt in MULTI_AZ:
        out.append(Check("fsx_multi_az", "pass", dt))
    elif dt:
        out.append(Check("fsx_multi_az", "fail", f"{dt} is not Multi-AZ; Multi-AZ is mandatory"))
    else:
        out.append(Check("fsx_multi_az", "fail", "deployment type could not be determined; Multi-AZ is mandatory"))

    if f.get("ssm_online") is True:
        out.append(Check("ssm_online", "pass", "instance is online in SSM"))
    else:
        out.append(Check("ssm_online", "warn", "instance not online in SSM; " + MANUAL))

    mpio = f.get("mpio_claimed")
    if mpio is True:
        out.append(Check("mpio_claimed", "pass", "MPIO claims iSCSI devices"))
    elif mpio is False:
        out.append(Check("mpio_claimed", "fail", "MPIO is not claiming iSCSI devices"))
    else:
        out.append(_unknown("mpio_claimed", "MPIO state"))

    iqn = f.get("host_iqn")
    out.append(Check("host_iqn", "pass", iqn) if iqn else _unknown("host_iqn", "host IQN"))

    luns = f.get("igroup_lun_count")
    if luns is None:
        out.append(_unknown("igroup_luns", "LUN mappings for the host IQN"))
    elif luns > 0:
        out.append(Check("igroup_luns", "pass", f"{luns} LUN(s) mapped to the host IQN"))
    else:
        out.append(Check("igroup_luns", "fail", "no LUNs mapped to the host IQN"))

    vols = f.get("volume_names")
    cg = f.get("consistency_group")
    if vols is None:
        out.append(_unknown("consistency_group", "volume layout"))
    elif len(vols) > 1 and not cg:
        out.append(Check("consistency_group", "fail",
                         f"{len(vols)} volumes but no consistency group; crash-consistent replication needs one"))
    else:
        out.append(Check("consistency_group", "pass", cg or "single volume, no consistency group needed"))

    lifs = f.get("lif_reachable")
    if not lifs:
        out.append(_unknown("lif_reachable", "iSCSI LIF reachability"))
    elif all(lifs):
        out.append(Check("lif_reachable", "pass", f"{len(lifs)} LIF(s) reachable on 3260"))
    else:
        out.append(Check("lif_reachable", "fail", f"{lifs.count(False)} of {len(lifs)} iSCSI LIF(s) unreachable"))

    st = f.get("drs_agent_state")
    if st == "CONTINUOUS":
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


def main():
    checks = evaluate(json.load(sys.stdin))
    w = max(len(c.name) for c in checks)
    for c in checks:
        print(f"{c.name:<{w}}  {c.status.upper():<4}  {c.detail}")
    return 0 if ok(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
