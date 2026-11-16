"""Shape ONTAP REST responses (as returned by the orchestrator's read-only ontap_get) into preflight facts.

Pure functions; scripts/preflight.sh does the Lambda calls and pipes the bodies in through the CLI.
A failed or unexpected response yields "unknown" (None / ""), never a guess.
"""
import json
import re
import sys

_OCTET = r"(?:0|[1-9][0-9]{0,2})"
_IPV4 = re.compile(rf"{_OCTET}(?:\.{_OCTET}){{3}}")


def _records(resp):
    """The records list, or None when resp is not a successful ONTAP collection body."""
    if isinstance(resp, dict) and isinstance(resp.get("records", []), list) and "error" not in resp:
        return resp.get("records", [])
    return None


def luns_and_volumes(igroups, maps):
    """(lun count, sorted volume names) for the LUNs mapped to the host's igroups; (None, None) if unknown.

    igroups: body of /protocols/san/igroups?initiators.name=<iqn>; maps: one /protocols/san/lun-maps
    body per igroup (lun.name is /vol/<volume>/[<qtree>/]<lun>; the igroup object has no initiators).
    """
    ig = _records(igroups)
    if ig is None or any(not isinstance(g, dict) or not g.get("name") for g in ig) or len(maps) < len(ig):
        return None, None
    luns = set()
    for m in maps:
        recs = _records(m)
        if recs is None:
            return None, None
        for r in recs:
            name = ((r or {}).get("lun") or {}).get("name") if isinstance(r, dict) else None
            if not isinstance(name, str) or not re.match(r"^/vol/[^/]+/.+", name):
                return None, None
            luns.add(name)
    return len(luns), sorted({n.split("/")[2] for n in luns})


def consistency_group(cgs, volumes):
    """Name of the first consistency group containing any of volumes, or "" if none/unknown."""
    recs = _records(cgs)
    if recs is None or not volumes:
        return ""
    for r in recs:
        names = {v.get("name") for v in (r.get("volumes") or []) if isinstance(v, dict)} if isinstance(r, dict) else set()
        if names & set(volumes) and isinstance(r.get("name"), str):
            return r["name"]
    return ""


def lif_ips(resp):
    """(valid IPv4 addresses, dropped raw values) from /network/ip/interfaces records."""
    good, dropped = [], []
    for r in _records(resp) or []:
        addr = ((r or {}).get("ip") or {}).get("address") if isinstance(r, dict) else None
        if addr is None:
            continue
        if isinstance(addr, str) and _IPV4.fullmatch(addr) and all(int(o) <= 255 for o in addr.split(".")):
            good.append(addr)
        else:
            dropped.append(str(addr))
    return good, dropped


def main(argv):
    cmd = argv[0] if argv else ""
    data = json.load(sys.stdin)
    if cmd == "luns":
        n, vols = luns_and_volumes(data.get("igroups"), data.get("maps") or [])
        print(json.dumps({"luns": n, "volumes": vols}))
    elif cmd == "cg":
        print(consistency_group(data.get("cgs"), data.get("volumes") or []))
    elif cmd == "lifs":
        good, dropped = lif_ips(data)
        for d in dropped:
            print(f"preflight: ignoring invalid iSCSI LIF address {d!r}", file=sys.stderr)
        print("\n".join(good))
    else:
        print("usage: ontap_facts luns|cg|lifs < json", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
