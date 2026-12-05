"""ONTAP-side facts for the onboarding preflight, gathered server-side with read-only GETs.

The shaping functions are pure; a failed or unexpected response yields "unknown" (None / ""), never a
guess. gather() performs the GET reads through the existing OntapClient (only .get is ever called) and
shapes them; each category is gathered independently so one failure leaves only that fact unknown.
"""
import re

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


def _cg_volumes(rec):
    return {v.get("name") for v in (rec.get("volumes") or []) if isinstance(v, dict)} if isinstance(rec, dict) else set()


def consistency_group(cgs, volumes):
    """Name of the first consistency group containing ALL of volumes, or "" if none/unknown."""
    recs = _records(cgs)
    if recs is None or not volumes:
        return ""
    for r in recs:
        if set(volumes) <= _cg_volumes(r) and isinstance(r.get("name"), str):
            return r["name"]
    return ""


def resolve_consistency_group(cgs, volumes, name=None):
    """(consistency group name, error). Without name: discovery (error is always ""). With an explicit
    name: it must exist and contain every volume, else ("", reason). If it cannot be verified (the
    lookup failed or the volumes are unknown), the name is kept as given."""
    if not name:
        return consistency_group(cgs, volumes), ""
    recs = _records(cgs)
    if recs is None or not volumes:
        return name, ""
    for r in recs:
        if isinstance(r, dict) and r.get("name") == name:
            missing = sorted(set(volumes) - _cg_volumes(r))
            if missing:
                return "", f"consistency group {name!r} does not contain volume(s): {', '.join(missing)}"
            return name, ""
    return "", f"consistency group {name!r} not found on the SVM"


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


def parse_request(event):
    """(svm or None, iqn, consistency group or None) from a preflight_facts event; ValueError when malformed."""
    iqn = event.get("iqn")
    if not isinstance(iqn, str) or not iqn.strip():
        raise ValueError("preflight_facts needs a non-empty 'iqn'")
    for field in ("svm", "consistencyGroup"):
        if event.get(field) is not None and not isinstance(event[field], str):
            raise ValueError(f"preflight_facts: '{field}' must be a string")
    return event.get("svm") or None, iqn, event.get("consistencyGroup") or None


def _scope(params, svm):
    return {**params, "svm.name": svm} if svm else params


def _err(category, exc):
    return f"{category}: {type(exc).__name__}"


def gather(ontap, svm, iqn, consistency_group=None):
    """Read the ONTAP facts the preflight needs (GET only) and return them in the shape of the preflight facts.

    {"luns": int|None, "volumes": list|None, "consistencyGroup": str, "consistencyGroupError": str,
     "lifIps": [str], "droppedLifs": [str], "errors": [str]}. A category whose read fails is recorded in
    "errors" (category and exception class only) and stays unknown; an explicit consistency_group name is
    kept as given when it cannot be verified.
    """
    errors = []
    luns, volumes = None, None
    try:
        igroups = ontap.get("/protocols/san/igroups", **_scope({"initiators.name": iqn, "fields": "name,uuid"}, svm))
        maps = []
        for g in [r.get("name") for r in (_records(igroups) or []) if isinstance(r, dict)]:
            if not g:
                continue
            maps.append(ontap.get("/protocols/san/lun-maps",
                                  **_scope({"igroup.name": g, "fields": "lun.name,igroup.name"}, svm)))
        luns, volumes = luns_and_volumes(igroups, maps)
    except Exception as e:  # noqa: BLE001 - any failure leaves the category unknown
        errors.append(_err("luns", e))
    cg, cg_err = (consistency_group or ""), ""
    if volumes:
        try:
            cgs = ontap.get("/application/consistency-groups", **_scope({"fields": "name,volumes.name"}, svm))
            cg, cg_err = resolve_consistency_group(cgs, volumes, consistency_group or None)
        except Exception as e:  # noqa: BLE001
            errors.append(_err("consistencyGroup", e))
    lif_ips_, dropped = [], []
    try:
        lifs = ontap.get("/network/ip/interfaces", **_scope({"services": "data_iscsi", "fields": "ip.address"}, svm))
        lif_ips_, dropped = lif_ips(lifs)
    except Exception as e:  # noqa: BLE001
        errors.append(_err("lifs", e))
    return {"luns": luns, "volumes": volumes, "consistencyGroup": cg, "consistencyGroupError": cg_err,
            "lifIps": lif_ips_, "droppedLifs": dropped, "errors": errors}
