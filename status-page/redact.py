"""Deterministic masking of identifiers in a status dict (stdlib only).

The hosted status page is served without authentication, so every string in the
status is scrubbed: IPs, IQNs, EC2/EBS/SG/subnet/VPC/ENI/AMI/FSx/SVM/DRS ids, account ids, ARNs and
SSM execution UUIDs. Masks are HMAC-SHA256 derived from a caller-supplied key, so the
same input always masks the same way (the page matches ids/IPs across fields) while an
outsider cannot reverse or confirm a guess without the key.

Only strings are rewritten; numbers, bools, None and dict keys are left alone.
"""

import hashlib
import hmac
import re

# Order matters: at one start position the first alternative wins. ARNs and IQNs go
# first so the ids/account numbers inside them are consumed whole; UUIDs go before the
# 12-digit check because a UUID's last group can be 12 digits.
_PATTERN = re.compile(
    r"(?P<arn>arn:aws[^\s]*)"
    r"|(?P<iqn>iqn\.[^\s,;]+)"
    r"|(?P<uuid>\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)"
    # Derived names: logic.py builds drl_<instance hex> (clone volumes, igroups, LUN paths).
    r"|(?P<drl>\bdrl_(?P<drlhex>[0-9a-f]{8,17})(?![0-9a-f]))"
    # FSx node names embed the file system id: FsxId<hex>-01 / -02 (the -NN suffix is kept).
    r"|(?P<fsxid>\bFsxId(?P<fsxhex>[0-9a-f]+))"
    # Real AWS forms only (8 or 17 hex), and the prefix must start a token, so hostnames
    # like sql-fs-01 or web-s-1a are not mistaken for ids.
    # #324: also FSx volume and SVM ids, EBS snapshots, network interfaces, VPCs and AMIs.
    r"|(?P<id>(?<![\w-])(?:i|vol|sg|subnet|fs|fsvol|svm|snap|eni|vpc|ami|s|drsjob|lt)-(?:[0-9a-f]{17}|[0-9a-f]{8})\b)"
    r"|(?P<ip>\b\d{1,3}(?:\.\d{1,3}){3}\b)"
    r"|(?P<acct>\b\d{12}\b)"
)


def _digest(key, kind, token):
    return hmac.new(key, f"{kind}\0{token}".encode(), hashlib.sha256).hexdigest()


def _mask(key, m):
    kind, token = next(k for k in ("arn", "iqn", "uuid", "drl", "fsxid", "id", "ip", "acct")
                       if m.group(k) is not None), m.group()
    if kind == "drl":  # tail equals the masked i-<hex> id's suffix; no underscore added
        return "drl_" + _digest(key, "id", "i-" + m.group("drlhex"))[:8]
    if kind == "fsxid":  # same digest as the matching fs-<hex> id
        return "FsxId" + _digest(key, "id", "fs-" + m.group("fsxhex"))[:8]
    if kind == "arn":
        return "<arn>"
    if kind == "acct":
        return "<account>"
    h = _digest(key, kind, token)
    if kind == "iqn":
        return f"iqn.masked:{h[:8]}"
    if kind == "id":
        return f"{token.split('-', 1)[0]}-{h[:8]}"
    if kind == "ip":
        return f"10.255.{int(h[0:2], 16)}.{int(h[2:4], 16)}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"  # uuid


def redact(status, key):
    """Return a copy of `status` with every identifier in every string masked."""
    def walk(v):
        if isinstance(v, str):
            return _PATTERN.sub(lambda m: _mask(key, m), v)
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [walk(x) for x in v]
        return v

    return walk(status)
