"""Orchestrator configuration (environment) and host-name normalisation."""

import os
from dataclasses import dataclass, field, replace

from .logic import DEFAULT_BACKEND


def _ids(value):
    return [g for g in (value or "").split(",") if g]


@dataclass
class Config:
    svm: str
    param_prefix: str = "/drs-fsxn"
    qos_policy: str = ""
    qos_max_iops: int = 0
    qos_max_mbps: int = 0
    drill_ttl_hours: int = 72
    isolated_sg_ids: list = field(default_factory=list)
    drill_sg_ids: list = field(default_factory=list)
    recovery_sg_ids: list = field(default_factory=list)
    sns_topic: str = ""
    # #152: 0 = no wait. ONTAP keeps a stopped host's sessions for about 12 minutes (L-34, #151), so a wait for
    # them to clear always ran out; the forced initiator removal is the fence. Kept for operators who want it.
    fence_wait_seconds: int = 0
    poll_seconds: int = 10
    # #152: after the old IQN's sessions are shut down, look again this many seconds later (liveness check).
    session_recheck_seconds: int = 5
    # #150: Automation started for a DRS launch as soon as the instance runs (empty = early trigger off).
    early_trigger_document: str = ""
    # #316: the role of DRS-launched instances; an Automation it started may attach only the instance itself, with no
    # break-glass parameter (empty = not checked, as before)
    recovery_role_name: str = ""
    # #180: the longest any lock this code sets or extends may last (lab: a few hours, so teardown is never blocked).
    lock_max_hours: int = 840
    # #180: a drill that passed extends its restore point's lock to this many hours (clipped to lock_max_hours).
    verified_lock_hours: int = 840
    # #180: sweep warns when a verified-good restore point's lock ends within this many hours.
    verified_warn_hours: int = 48
    anomaly_growth_pct: int = 20  # ladder_check: snapshot growth, percent of the volume per hour (#180)
    # #125: the backend (file system) this orchestrator acts on; host records of other backends are not its own.
    backend: str = DEFAULT_BACKEND
    # #125: whether host records that name no backend are this backend's: true for the only backend on its prefix
    # and for "default"; false for a backend sharing its prefix with others (its records must name it).
    claims_unnamed: bool = True
    # #125 phase 2: the deployment's own SSM prefix (PARAM_PREFIX). Disk reports stay under it whatever backend a
    # host belongs to: the guest's DiskReport document knows only this prefix. Empty means param_prefix.
    deployment_prefix: str = ""

    @classmethod
    def from_env(cls, env=None):
        env = env if env is not None else os.environ

        def number(key, default):
            return int(env.get(key, str(default)) or default)  # an empty value means the default

        prefix = env.get("PARAM_PREFIX", "/drs-fsxn").rstrip("/")
        return cls(
            svm=env.get("SVM_NAME", ""),  # #125 phase 2: a registry deployment has no single SVM
            param_prefix=prefix,
            deployment_prefix=prefix,
            qos_policy=env.get("QOS_POLICY_NAME", ""),
            qos_max_iops=number("QOS_MAX_IOPS", 0),
            qos_max_mbps=number("QOS_MAX_MBPS", 0),
            drill_ttl_hours=number("DRILL_TTL_HOURS", 72),
            isolated_sg_ids=_ids(env.get("ISOLATED_SECURITY_GROUP_IDS")),
            drill_sg_ids=_ids(env.get("DRILL_SECURITY_GROUP_IDS")),
            recovery_sg_ids=_ids(env.get("RECOVERY_SECURITY_GROUP_IDS")),
            sns_topic=env.get("SNS_TOPIC_ARN", ""),
            fence_wait_seconds=number("FENCE_WAIT_SECONDS", 0),
            session_recheck_seconds=number("SESSION_RECHECK_SECONDS", 5),
            early_trigger_document=env.get("EARLY_TRIGGER_DOCUMENT", ""),
            recovery_role_name=env.get("RECOVERY_ROLE_NAME", ""),
            lock_max_hours=number("LOCK_MAX_HOURS", 840),
            verified_lock_hours=number("VERIFIED_LOCK_HOURS", 840),
            verified_warn_hours=number("VERIFIED_WARN_HOURS", 48),
            anomaly_growth_pct=number("ANOMALY_GROWTH_PCT", 20),
        )

    def for_backend(self, backend, claims_unnamed=True):
        """#125: this configuration for one backend of the registry (its SVM, SSM prefix and name)."""
        return replace(self, svm=backend.svm, param_prefix=backend.param_prefix, backend=backend.name,
                       claims_unnamed=claims_unnamed, deployment_prefix=self.deployment_prefix or self.param_prefix)

    def host_param(self, host):
        return f"{self.param_prefix}/host/{host}"

    def ladder_param(self, volume):
        """ladder_check's last snapshot-space sample of a volume (#180). #125: backends may share a prefix and volume
        names repeat across SVMs, so a backend other than "default" keeps its samples under its own name."""
        if self.backend != DEFAULT_BACKEND:
            return f"{self.param_prefix}/ladder/{self.backend}/{volume}"
        return f"{self.param_prefix}/ladder/{volume}"

    def disk_report_param(self, instance_id):
        return f"{self.deployment_prefix or self.param_prefix}/disks/{instance_id}"


def normalize_host(name):
    return (name or "").split(".")[0].upper()
