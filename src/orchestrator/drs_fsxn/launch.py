"""Steps around the guest attach: early trigger, network opening, session gate, containment, finalize.

Order for one DRS launch (each step is a Lambda action, see handler.py):
  early_trigger    The instance is running: start the attach Automation now instead of waiting for DRS (#150).
  prepare          (workflows.py) Decide drill or recovery; build drill clones, or fence and rotate the IQN.
  open_network     The guest has switched to its assigned IQN: only now allow iSCSI.
  verify_sessions  After the guest logs in: only the assigned IQN may be logged in, else contain the instance.
  finalize         Containment check (also after a failure), mark a passed drill verified-good, notify.

Every instance boots in the isolated security group, which has no iSCSI access. "Contain" or "isolate" means putting
it back there.

Codes used below:
  #150  Early trigger: start the attach when the instance reaches `running`, about 6 minutes before DRS would.
  #180  Locked restore points: a passed drill marks the snapshot it cloned as verified-good.
  G-01  The DR instance must never log in to production LUNs: isolated SG, unique IQN, session gate.
  G-11  Drill identity conflicts (hostname, AD, DNS): the drill network allows iSCSI only.
  L-17  Lab incident: drills logged in to production as the production IQN; hence the session gate.
  B-22  Only DRS recovery instances are ever isolated, never an instance an Automation was started for by mistake.
"""

import json
import re
import uuid

from . import logic
from .config import normalize_host
from .logic import DRILL, NOOP, RECOVERY, FailClosed


# Tags that mark an instance DRS launched, or one the orchestrator already tagged with its protected host.
DRS_MANAGED_TAG, DRS_MANAGED_VALUE = "AWSElasticDisasterRecoveryManaged", "drs.amazonaws.com"
HOST_TAG = "drs-fsxn:host"


def _security_group_ids(instance):
    """Every security group id on the instance, from its interfaces and the instance itself."""
    ids = {group.get("GroupId")
           for interface in instance.get("NetworkInterfaces") or []
           for group in interface.get("Groups") or []}
    ids |= {group.get("GroupId") for group in instance.get("SecurityGroups") or []}
    return sorted(i for i in ids if i)


class LaunchMixin:
    def early_trigger(self, instance_id):
        """#150: an instance entered `running`. If it is a DRS launch of a protected host, start the attach now
        instead of waiting about 6 minutes for DRS's post-launch action, which stays as the fallback.

        Only starts an Automation; it changes nothing on the instance, ONTAP or the host record. The Automation waits
        for DRS to register the instance and for its SSM agent, then runs the same PostLaunchTrigger document, whose
        isolated-SG guard and per-instance marker make the later DRS run wait for this one instead of repeating it.
        """
        document = self.cfg.early_trigger_document
        if not document:
            return {"instanceId": instance_id, "started": False, "reason": "early trigger disabled"}
        instance = self.aws.instance(instance_id)
        if not instance:
            return {"instanceId": instance_id, "started": False, "reason": "instance not found"}

        # A DRS launch boots in the isolated security group(s) and nothing else.
        groups = _security_group_ids(instance)
        if not groups or not self.cfg.isolated_sg_ids or set(groups) != set(self.cfg.isolated_sg_ids):
            return {"instanceId": instance_id, "started": False, "reason": "not in the isolated security group only"}

        # ...and carries the DRS tag or our host tag.
        tags = {tag.get("Key"): tag.get("Value") for tag in instance.get("Tags", []) or []}
        if tags.get(DRS_MANAGED_TAG) != DRS_MANAGED_VALUE and not tags.get(HOST_TAG):
            return {"instanceId": instance_id, "started": False, "reason": "not a DRS launch of a protected host"}

        # EC2 can send `running` twice for one DRS launch (lab run 12: 1 to 2 minutes apart, on every launch). One
        # Automation per instance: the token is the same for every event of this instance, so SSM returns the run
        # the first event started instead of starting a second one that races it on the guest.
        token = str(uuid.uuid5(uuid.NAMESPACE_URL, f"drs-fsxn/early-trigger/{instance_id}"))
        execution = self.aws.start_automation(document, {"InstanceId": [instance_id]}, client_token=token)
        self._note(f"#150: early trigger {execution} started for {instance_id} (client token {token})")
        return {"instanceId": instance_id, "started": True, "executionId": execution}

    def open_network(self, instance_id, mode_override="auto"):
        """Allow iSCSI only after prepare and the guest's IQN change (G-01/G-11).

        The mode is detected again from DRS, never taken from the input, and the instance must have been prepared:
        a drill needs its drill igroup, a recovery needs the host record to name this instance.
        """
        mode, _, recovery_instance = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        _, record, _ = self._host_of(recovery_instance)
        if mode == DRILL:
            if not self.ontap.igroup(self.cfg.svm, logic.drill_tag(instance_id)):
                raise FailClosed("drill not prepared for this instance")
            groups = self.cfg.drill_sg_ids
        else:
            if record.get("instanceId") != instance_id:
                raise FailClosed("recovery not prepared for this instance")
            groups = self.cfg.recovery_sg_ids
        if not groups:
            raise FailClosed(f"no security groups configured for {mode}")
        self.aws.set_security_groups(instance_id, groups)
        self._note(f"G-01/G-11: {mode} network opened with {groups}")
        return {"mode": mode, "securityGroups": groups}

    def verify_sessions(self, instance_id, mode_override="auto"):
        """Gate between guest login and disk attach (L-17): only the assigned IQN may be logged in.

        A session as any other IQN isolates the instance, sends an alert and fails the run. No session at all also
        fails the run (the guest did not log in), without isolating.
        """
        mode, _, recovery_instance = self._detect(instance_id, mode_override)
        if mode == NOOP:
            return {"mode": NOOP}
        host, _, _ = self._host_of(recovery_instance)
        expected = self._expected_iqn(mode, host, instance_id)
        try:
            sessions = self._instance_sessions(instance_id, expected)
        except FailClosed as e:
            cut = self._isolate(instance_id, str(e))
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN CONTAINED {instance_id}", f"{e}; {cut}")
            raise
        if not sessions:
            raise FailClosed(f"{instance_id} has no iSCSI session as {expected}")
        return {"mode": mode, "sessions": len(sessions), "iqn": expected}

    # arn:<partition>:sts::<account>:assumed-role/<role>/<session>; an EC2 instance profile's session is the instance id
    _ASSUMED_ROLE = re.compile(r"arn:[^:]+:sts::\d+:assumed-role/(?P<role>[^/]+)/(?P<session>[^/]+)")

    def _assert_starter(self, instance_id, execution_id, mode_override, allow_fence_stop):
        """#316: an Automation started by a DRS-launched instance (the recovery role) attaches only that instance and
        never with a break-glass parameter. Otherwise a compromised drill or recovery instance could start AttachLuns
        against another recovery instance with AllowFenceStop=true and re-run a recovery.

        Not checked without a configured recovery role or an execution id (a direct invocation: operators and tests).
        Any other starter (an operator, the Lambda's early trigger) is not limited. A failed lookup fails closed.
        """
        role = self.cfg.recovery_role_name
        if not role or not execution_id:
            return
        try:
            started_by = self.aws.automation_started_by(execution_id)
        except Exception as e:  # noqa: BLE001 - fail closed: the caller could not be checked
            raise FailClosed(f"#316: could not read who started Automation {execution_id} ({type(e).__name__}: "
                             f"{e}); nothing was changed") from e
        m = self._ASSUMED_ROLE.fullmatch(started_by or "")
        if not m or m["role"] != role:
            return
        if m["session"] != instance_id:
            raise FailClosed(f"#316: instance {m['session']} started the attach for another instance {instance_id}; "
                             "an instance may attach only itself. Nothing was changed")
        if (mode_override or "auto") != "auto" or str(allow_fence_stop or "default") != "default":
            raise FailClosed(f"#316: instance {instance_id} started its attach with a break-glass parameter "
                             f"(ModeOverride={mode_override}, AllowFenceStop={allow_fence_stop}); only an operator may "
                             "set them. Nothing was changed")
        self._note(f"#316: started by the instance itself ({started_by})")

    def _contain_after_failure(self, instance_id):
        """Failure path: never leave a failed drill with iSCSI access; check recoveries for wrong IQNs.

        Only DRS recovery instances are ever isolated (B-22): an Automation started by mistake for any other
        instance, such as a production server, must not swap that instance's security groups.
        Returns what was done, for the notification.
        """
        try:
            known = self.aws.recovery_instance(instance_id) is not None
        except Exception:  # DRS unavailable: still treat as possibly ours and classify below
            known = True
        if not known:
            return "none: not a DRS recovery instance (left untouched)"

        try:
            mode, _, recovery_instance = self._detect(instance_id)
        except Exception as e:  # cannot classify: isolate (fail closed)
            return f"isolated (mode unknown); {self._isolate(instance_id, f'mode unknown after failure: {e}')}"
        if mode == DRILL:
            return f"isolated (drill); {self._isolate(instance_id, 'drill failed')}"
        if mode == RECOVERY:
            # A failed recovery is isolated when a session uses an IQN other than its assigned one, and also when
            # that cannot be checked (#277): an unknown host or an unreachable ONTAP must not leave it open.
            try:
                host, _, _ = self._host_of(recovery_instance)
                expected = self._expected_iqn(mode, host, instance_id)
            except Exception as e:  # noqa: BLE001 - fail closed
                cut = self._isolate(instance_id, f"failed recovery, host unknown ({type(e).__name__}: {e})")
                return f"isolated (host unknown); {cut}"
            try:
                self._instance_sessions(instance_id, expected)
            except FailClosed as e:
                return f"isolated (unexpected sessions); {self._isolate(instance_id, str(e))}"
            except Exception as e:  # noqa: BLE001 - fail closed
                cut = self._isolate(instance_id, f"failed recovery, sessions not checked ({type(e).__name__}: {e})")
                return f"isolated (sessions could not be checked); {cut}"
        return "no containment needed"

    def finalize(self, instance_id, mode, hostname, status="Success", detail=""):
        """Last step of every run, also after a failure: containment, the verified-good mark, one notification.

        Raises FailClosed when the instance had to be contained after a run that reported success, and when the
        containment after a failure failed (after the notification, which says so).
        """
        # 1. Containment. #277: when containment itself fails, the notification still goes out, saying so.
        contain_error = None
        if status != "Success":
            try:
                contained = self._contain_after_failure(instance_id)
            except Exception as e:  # noqa: BLE001 - reported below, then raised
                contain_error = e
                contained = (f"FAILED ({type(e).__name__}: {e}); check the instance's security groups and iSCSI "
                             "sessions by hand")
            detail = f"{detail}; containment: {contained}"
        elif mode in (DRILL, RECOVERY):
            # Any session with an unexpected IQN re-isolates the instance (G-01).
            try:
                self._instance_sessions(instance_id, self._expected_iqn(mode, hostname, instance_id))
            except FailClosed as e:
                cut = self._isolate(instance_id, str(e))
                status, detail = "Contained", f"{e}; instance re-isolated; {cut}"

        # 2. A drill that passed marks the snapshot it cloned as verified-good (#180), and says why when it cannot.
        outcome = {}
        if status == "Success" and mode == DRILL:
            outcome = self._mark_verified_or_alert(instance_id, hostname)
            self._record_drill_attach(instance_id, hostname)

        # 3. One notification with the outcome.
        subject = f"DRS-FSxN {mode} {status}: {hostname} {instance_id}"
        self.aws.notify(self.cfg.sns_topic, subject, json.dumps(
            {"instanceId": instance_id, "mode": mode, "host": hostname, "status": status, "detail": detail,
             **outcome}))
        if contain_error is not None:
            raise FailClosed(f"containment of {instance_id} failed: {contain_error}") from contain_error
        if status == "Contained":
            raise FailClosed(detail)
        return {"status": status}

    def _mark_verified_or_alert(self, instance_id, hostname):
        """#180: marking a verified-good restore point never fails the drill; a failure is noted and alerted.

        Returns the fields finalize adds to its notification: verifiedGood (snapshot and lockUntil, or None) and,
        when nothing was marked, verifiedGoodNotMarked with the reason (#222).
        """
        try:
            mark, why = self._mark_verified(instance_id, hostname)
        except Exception as e:  # noqa: BLE001 - the drill itself passed
            self._note(f"#180: verified-good not marked: {e}")
            self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN verified-good not marked: {hostname} {instance_id}",
                            json.dumps({"instanceId": instance_id, "host": hostname, "error": str(e)}))
            return {"verifiedGood": None, "verifiedGoodNotMarked": f"{type(e).__name__}: {e}"}
        if mark is None:
            return {"verifiedGood": None, "verifiedGoodNotMarked": why}
        return {"verifiedGood": {"snapshot": mark["snapshot"], "lockUntil": mark["lockUntil"]}}

    def _record_drill_attach(self, instance_id, hostname):
        """Record in the host record that this drill's attach passed: lastDrill {jobId, instanceId, status, at}.

        DRS's post-launch action only waits for this attach, and the restart that ends DRS's post-launch conversion
        can end that wait: DRS then reports the action FAILED although the attach passed (lab run 12). The status
        page's "last drill" check reads this record to tell the two apart. Never fails the drill; a failure is noted.
        """
        try:
            host = normalize_host(hostname)
            job_id = self._drill_job(instance_id)
            if not job_id:
                self._note(f"drill result not recorded for {host}: no DRS job id for {instance_id}")
                return
            self._update_host_record(host, {"lastDrill": {"jobId": job_id, "instanceId": instance_id,
                                                          "status": "Success", "at": logic.iso_utc(self._now())}})
        except Exception as e:  # noqa: BLE001 - the drill itself passed
            self._note(f"drill result not recorded for {hostname}: {type(e).__name__}: {e}")
