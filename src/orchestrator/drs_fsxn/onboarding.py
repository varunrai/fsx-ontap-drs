"""Onboarding and diagnostics: host registration and the inspect helper."""


from . import logic
from .logic import FailClosed

from .config import normalize_host


class OnboardingMixin:
    REGISTRABLE_SETTINGS = {"consistencyGroup", "allowInconsistentSnapshots", "services", "volumes",
                            "allowFenceStop", "snapshotSelection", "sessionsPerTarget", "bootLogin"}

    def register_source(self, hostname, instance_id, iqn=None, settings=None):
        """Create/update the host record. Validates that the IQN really maps production LUNs."""
        host = normalize_host(hostname)
        logic.validate_instance_id(instance_id)
        unknown = set(settings or {}) - self.REGISTRABLE_SETTINGS
        if unknown:
            raise ValueError(f"unknown settings {sorted(unknown)}")
        sel = (settings or {}).get("snapshotSelection")
        if sel is not None and sel not in logic.SELECTIONS:
            raise ValueError(f"snapshotSelection must be one of {list(logic.SELECTIONS)}, not {sel!r}")
        if self.aws.instance_state(instance_id) in logic.GONE_STATES:
            raise FailClosed(f"{instance_id} does not exist")
        rec = self.aws.get_json_param(self.cfg.host_param(host)) or {}
        if rec and not self._own_record(rec):
            raise ValueError(f"host {host} is registered on backend {rec.get('backend') or '(none named)'!r}, not on "
                             f"{self.cfg.backend!r}")
        iqn = iqn or rec.get("iqn") or f"iqn.1991-05.com.microsoft:{host.lower()}"
        luns = self._prod_luns(iqn)
        vols = sorted({logic.lun_volume(lun) for lun in luns})
        merged = {**rec, **(settings or {}), "hostname": host, "iqn": iqn, "instanceId": instance_id}
        if len(vols) > 1 and not merged.get("consistencyGroup") and not merged.get("allowInconsistentSnapshots"):
            raise ValueError(f"LUNs span {vols}: set consistencyGroup (G-09)")
        if len(vols) > 1 and merged.get("snapshotSelection") != "latest":
            raise ValueError(f"LUNs span {vols}: {logic.ONE_VOLUME}")
        # #125: a record of the default backend carries no "backend" key, as before.
        owner = {} if self.cfg.backend == logic.DEFAULT_BACKEND else {"backend": self.cfg.backend}
        merged = self._update_host_record(host, {**(settings or {}), "hostname": host, "iqn": iqn,
                                                 "instanceId": instance_id, **owner})
        return {"host": merged, "luns": [lun["name"] for lun in luns], "volumes": vols}

    def inspect(self, instance_id=None):
        sessions = self.ontap.iscsi_sessions(self.cfg.svm)
        out = {"iscsiLifs": self.ontap.iscsi_lifs(self.cfg.svm), "sessions": [
            {"iqn": (s.get("initiator") or {}).get("name"),
             "ips": [(c.get("initiator_address") or {}).get("address") for c in s.get("connections", []) or []],
             "igroups": [g.get("name") for g in s.get("igroups", []) or []]}
            for s in sessions]}
        if instance_id:
            tag = logic.drill_tag(instance_id)
            out["drillVolumes"] = [v["name"] for v in self.ontap.volumes(self.cfg.svm, f"{tag}_*")]
            out["drillIgroup"] = bool(self.ontap.igroup(self.cfg.svm, tag))
            out["instanceIps"] = self.aws.instance_private_ips(instance_id)
        return out
