"""#125: the registry of backends, the FSx for ONTAP file systems one orchestrator manages.

A backend is one SVM on one file system: its ONTAP management address, the secret with the ONTAP credentials, the SVM
name, optionally the file system id and the SSM prefix its host records live under. The registry is one JSON object
{name: backend} in the SSM parameter BACKENDS_PARAM names. Without BACKENDS_PARAM it is the one backend "default",
built from the environment a single-file-system deployment always had, so such a deployment behaves as before.

A missing or invalid registry is an error; it never falls back to the environment.
"""

import re
from dataclasses import dataclass

from .logic import DEFAULT_BACKEND as DEFAULT

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
PREFIX_RE = re.compile(r"^/[A-Za-z0-9_./-]+$")
REQUIRED = ("ontapHost", "secretArn", "svm")
OPTIONAL = ("fsxId", "paramPrefix")


@dataclass(frozen=True)
class Backend:
    name: str
    ontap_host: str
    secret_arn: str
    svm: str
    fsx_id: str = ""
    param_prefix: str = ""


def _prefix(value, default_prefix, where):
    prefix = (value or default_prefix or "").rstrip("/")
    if not PREFIX_RE.match(prefix):
        raise ValueError(f"{where}: paramPrefix {value!r} is not an SSM path (/...)")
    return prefix


def parse_registry(data, default_prefix):
    """{name: Backend} from the registry JSON. Raises ValueError on anything it does not fully understand."""
    if not isinstance(data, dict) or not data:
        raise ValueError("backend registry must be a non-empty JSON object {name: backend}")
    backends, seen = {}, {}
    for name, spec in data.items():
        where = f"backend {name!r}"
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ValueError(f"{where}: the name must match {NAME_RE.pattern}")
        if not isinstance(spec, dict):
            raise ValueError(f"{where}: must be a JSON object")
        unknown = set(spec) - set(REQUIRED) - set(OPTIONAL)
        if unknown:
            raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
        for key in REQUIRED:
            if not isinstance(spec.get(key), str) or not spec[key]:
                raise ValueError(f"{where}: {key} is required")
        target = (spec["ontapHost"], spec["svm"])
        if target in seen:
            raise ValueError(f"{where}: same ONTAP and SVM as backend {seen[target]!r}")
        seen[target] = name
        backends[name] = Backend(name, spec["ontapHost"], spec["secretArn"], spec["svm"], spec.get("fsxId") or "",
                                 _prefix(spec.get("paramPrefix"), default_prefix, where))
    return backends


def load_registry(env, aws):
    """The registry: the BACKENDS_PARAM parameter when set, else the one backend "default" from the environment."""
    default_prefix = env.get("PARAM_PREFIX", "/drs-fsxn")
    name = env.get("BACKENDS_PARAM")
    if name:
        data = aws.get_json_param(name)
        if data is None:
            raise ValueError(f"backend registry parameter {name} does not exist")
        return parse_registry(data, default_prefix)
    single = {"ontapHost": env.get("ONTAP_HOST", ""), "secretArn": env.get("ONTAP_SECRET_ARN", ""),
              "svm": env.get("SVM_NAME", "")}
    if env.get("FSX_FILE_SYSTEM_ID"):
        single["fsxId"] = env["FSX_FILE_SYSTEM_ID"]
    return parse_registry({DEFAULT: single}, default_prefix)
