"""Backends of the status page: one backend = one orchestrator deployment (one FSx for ONTAP file system).

A backend is a dict with the keys in BACKEND_KEYS. They come from the config (single-backend keys or an
explicit `backends` list) and from tag discovery of orchestrator Lambda functions. Read-only; stdlib only.
"""

import json
import threading
import time

# registryName: the backend's name in its orchestrator's backend registry (#125); its ONTAP reads send it as
# "backend". Absent for a deployment that serves one file system.
BACKEND_KEYS = ("name", "function", "fsxId", "svm", "paramPrefix", "automationDoc", "ontapHost", "secretArn",
                "isolatedSg", "recoveryProfile", "postLaunchDoc", "drSubnetId", "diskPrefix", "registryName")
TAG_PREFIX = "drs-fsxn:"
_REQUIRED = (("fsxId", "fsx-id"), ("svm", "svm"), ("paramPrefix", "param-prefix"),
             ("automationDoc", "automation-doc"))
# The expected launch setup of the deployment's hosts (readiness checks): each deployment has its own isolated SG,
# recovery profile and post-launch document. A backend without them is checked against the page's own config.
_OPTIONAL = (("ontapHost", "ontap-host"), ("secretArn", "status-secret-arn"), ("isolatedSg", "isolated-sg"),
             ("recoveryProfile", "recovery-profile"), ("postLaunchDoc", "post-launch-doc"), ("drSubnetId", "dr-subnet"))


def backend_from_tags(function_name, tags):
    """Backend dict from a function's tags, or None when a required tag is missing."""
    name = tags.get(TAG_PREFIX + "backend")
    backend = {"name": name, "function": function_name}
    if not name:
        return None
    for key, tag in _REQUIRED:
        if not tags.get(TAG_PREFIX + tag):
            return None
        backend[key] = tags[TAG_PREFIX + tag]
    for key, tag in _OPTIONAL:
        if tags.get(TAG_PREFIX + tag):
            backend[key] = tags[TAG_PREFIX + tag]
    return backend


def discover(cli, name_prefix):
    """(backends, errors) from tagged Lambda functions whose name starts with name_prefix."""
    resp = cli.call("resourcegroupstaggingapi", "get-resources", "--tag-filters",
                    json.dumps([{"Key": TAG_PREFIX + "backend"}]), "--resource-type-filters", "lambda:function")
    found, errors = [], []
    for entry in resp.get("ResourceTagMappingList") or []:
        function = (entry.get("ResourceARN") or "").rsplit(":", 1)[-1]
        if not function.startswith(name_prefix):
            continue
        tags = {t.get("Key"): t.get("Value") for t in entry.get("Tags") or []}
        backend = backend_from_tags(function, tags)
        if backend is None:
            errors.append(f"discovery: {function} lacks a required drs-fsxn tag, skipped")
        else:
            found.append(backend)
    return found, errors


def resolve_backends(cfg, discovered):
    """Primary backend first, then discovered ones sorted by name; explicit cfg["backends"] wins."""
    explicit = cfg.get("backends")
    if explicit:
        return list(explicit)
    primary = {"name": cfg.get("backendName") or cfg.get("fsxId"), "function": cfg.get("function"),
               "fsxId": cfg.get("fsxId"), "svm": cfg.get("svm"), "paramPrefix": cfg.get("paramPrefix"),
               "automationDoc": cfg.get("automationDoc")}
    for key in ("ontapHost", "secretArn"):
        if cfg.get(key):
            primary[key] = cfg[key]
    rest = [b for b in sorted(discovered, key=lambda b: b.get("name") or "")
            if b.get("paramPrefix") != primary["paramPrefix"]]
    return [primary] + rest


def backend_cfg(base, backend):
    """The collector cfg for one backend: base overlaid with the backend's own values."""
    out = dict(base)
    # #125: disk reports live under the deployment's prefix, which a backend of a registry names (diskPrefix); any
    # other backend's disk reports are under its own paramPrefix
    out.pop("diskPrefix", None)
    for key in ("function", "fsxId", "svm", "paramPrefix", "diskPrefix", "automationDoc", "ontapHost", "secretArn"):
        if backend.get(key):
            out[key] = backend[key]
    # what this deployment's hosts are expected to be launched with (readiness checks)
    for key in ("recoveryProfile", "postLaunchDoc", "drSubnetId"):
        if backend.get(key):
            out[key] = backend[key]
    if backend.get("isolatedSg"):
        out["securityGroups"] = {**(base.get("securityGroups") or {}), "isolated": [backend["isolatedSg"]]}
    out["backendName"] = backend.get("name")
    # #245: the readiness fixes name the file system; never inherit another backend's registry name
    out.pop("registryName", None)
    if backend.get("registryName"):
        out["registryName"] = backend["registryName"]
    return out


class DiscoveryCache:
    """discover() cached for ttl seconds; a failing discovery returns the last good value, never raises."""

    def __init__(self, cli, name_prefix, ttl, clock=time.time):
        self.cli, self.name_prefix, self.ttl, self.clock = cli, name_prefix, ttl, clock
        self._value, self._at, self._lock = None, None, threading.Lock()

    def get(self):
        with self._lock:
            now = self.clock()
            if self._value is not None and now - self._at < self.ttl:
                return self._value
            try:
                self._value, self._at = discover(self.cli, self.name_prefix), now
                return self._value
            except Exception as exc:  # noqa: BLE001 - discovery must never break the page
                msg = f"discovery: {exc}"
                if self._value is not None:
                    return self._value[0], [msg]
                return [], [msg]
