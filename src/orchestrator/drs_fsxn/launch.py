"""Steps around the guest attach: early trigger, network opening, session gate, containment, finalize."""

import json

from . import logic
from .logic import DRILL, NOOP, RECOVERY, FailClosed


DRS_MANAGED_TAG, DRS_MANAGED_VALUE = "AWSElasticDisasterRecoveryManaged", "drs.amazonaws.com"
HOST_TAG = "drs-fsxn:host"


def _security_group_ids(instance):
    """Every security group id on the instance, from its interfaces and the instance itself."""
    ids = {g.get("GroupId") for n in instance.get("NetworkInterfaces") or [] for g in n.get("Groups") or []}
    ids |= {g.get("GroupId") for g in instance.get("SecurityGroups") or []}
    return sorted(i for i in ids if i)


class LaunchMixin:
    def early_trigger(self, instance_id):
        """#150: an instance entered `running`. If it is a DRS launch of a protected host, start the attach now
        instead of waiting about 6 minutes for DRS's post-launch action, which stays as the fallback.

        Only starts an Automation; it changes nothing on the instance, ONTAP or the host record. The Automation waits
        for DRS to register the instance and for its SSM agent, then runs the same PostLaunchTrigger document, whose
        isolated-SG guard and per-instance marker make the later DRS run wait for this one instead of repeating it.
        """
        doc = self.cfg.early_trigger_document
        if not doc:
            return {"instanceId": instance_id, "started": False, "reason": "early trigger disabled"}
        inst = self.aws.instance(instance_id)
        if not inst:
            return {"instanceId": instance_id, "started": False, "reason": "instance not found"}
        groups = _security_group_ids(inst)
        if not groups or not self.cfg.isolated_sg_ids or set(groups) != set(self.cfg.isolated_sg_ids):
            return {"instanceId": instance_id, "started": False, "reason": "not in the isolated security group only"}
        tags = {t.get("Key"): t.get("Value") for t in inst.get("Tags", []) or []}
        if tags.get(DRS_MANAGED_TAG) != DRS_MANAGED_VALUE and not tags.get(HOST_TAG):
            return {"instanceId": instance_id, "started": False, "reason": "not a DRS launch of a protected host"}
        execution = self.aws.start_automation(doc, {"InstanceId": [instance_id]})
        self._note(f"#150: early trigger {execution} started for {instance_id}")
        return {"instanceId": instance_id, "started": True, "executionId": execution}

    def open_network(self, instance_id, mode_override="auto"):
        """Allow iSCSI only after prepare + guest IQN change. Mode is re-derived, never trusted from input."""
        mode, _, ri = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        host, rec, _ = self._host_of(ri)
        if mode == DRILL:
            if not self.ontap.igroup(self.cfg.svm, logic.drill_tag(instance_id)):
                raise FailClosed("drill not prepared for this instance")
            groups = self.cfg.drill_sg_ids
        else:
            if rec.get("instanceId") != instance_id:
                raise FailClosed("recovery not prepared for this instance")
            groups = self.cfg.recovery_sg_ids
        if not groups:
            raise FailClosed(f"no security groups configured for {mode}")
        self.aws.set_security_groups(instance_id, groups)
        self._note(f"G-01/G-11: {mode} network opened with {groups}")
        return {"mode": mode, "securityGroups": groups}

    def verify_sessions(self, instance_id, mode_override="auto"):
        """Gate between guest login and disk attach (L-17): only the assigned IQN may be logged in."""
        mode, _, ri = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        host, _, _ = self._host_of(ri)
        expected = self._expected_iqn(mode, host, instance_id)
        try:
            ok = self._instance_sessions(instance_id, expected)
        except FailClosed as e:
            self._isolate(instance_id, str(e))
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN CONTAINED {instance_id}", str(e))
            raise
        if not ok:
            raise FailClosed(f"{instance_id} has no iSCSI session as {expected}")
        return {"mode": mode, "sessions": len(ok), "iqn": expected}

    def _contain_after_failure(self, instance_id):
        """Failure path: never leave a failed drill with iSCSI access; check recoveries for wrong IQNs.

        Only DRS recovery instances are ever isolated (B-22): an Automation started by mistake for any
        other instance, e.g. a production server, must not swap that instance's security groups.
        """
        try:
            known = self.aws.recovery_instance(instance_id) is not None
        except Exception:  # DRS unavailable: still treat as possibly ours and classify below
            known = True
        if not known:
            return "none: not a DRS recovery instance (left untouched)"
        try:
            mode, _, ri = self._detect(instance_id)
        except Exception as e:  # cannot classify -> isolate (fail closed)
            self._isolate(instance_id, f"mode unknown after failure: {e}")
            return "isolated (mode unknown)"
        if mode == DRILL:
            self._isolate(instance_id, "drill failed")
            return "isolated (drill)"
        if mode == RECOVERY:
            host, _, _ = self._host_of(ri)
            try:
                self._assert_no_unexpected_sessions(instance_id, self._expected_iqn(mode, host, instance_id))
            except FailClosed as e:
                self._isolate(instance_id, str(e))
                return "isolated (unexpected sessions)"
        return "no containment needed"

    def finalize(self, instance_id, mode, hostname, status="Success", detail=""):
        """Containment: any session with an unexpected IQN re-isolates the instance."""
        if status != "Success":
            detail = f"{detail}; containment: {self._contain_after_failure(instance_id)}"
        elif mode in (DRILL, RECOVERY):
            try:
                self._assert_no_unexpected_sessions(instance_id, self._expected_iqn(mode, hostname, instance_id))
            except FailClosed as e:
                self._isolate(instance_id, str(e))
                status, detail = "Contained", f"{e}; instance re-isolated"
        if status == "Success" and mode == DRILL:
            self._mark_verified_or_alert(instance_id, hostname)
        subject = f"DRS-FSxN {mode} {status}: {hostname} {instance_id}"
        self.aws.notify(self.cfg.sns_topic, subject, json.dumps(
            {"instanceId": instance_id, "mode": mode, "host": hostname, "status": status, "detail": detail}))
        if status == "Contained":
            raise FailClosed(detail)
        return {"status": status}

    def _mark_verified_or_alert(self, instance_id, hostname):
        """#180: marking a verified-good restore point never fails the drill; a failure is noted and alerted."""
        try:
            self._mark_verified(instance_id, hostname)
        except Exception as e:  # noqa: BLE001 - the drill itself passed
            self._note(f"#180: verified-good not marked: {e}")
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN verified-good not marked: {hostname} {instance_id}",
                            json.dumps({"instanceId": instance_id, "host": hostname, "error": str(e)}))
