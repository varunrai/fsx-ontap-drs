"""Recovery workflow: fence the old source, rotate the production IQN, clear its sessions."""

import json

from . import logic
from .logic import RECOVERY, FailClosed

def _aws_error(exc):
    """(code, message) when exc is a botocore ClientError (duck-typed; botocore is not needed to import this
    module), else None. Only the AWS error code and message text are returned."""
    response = getattr(exc, "response", None)
    err = response.get("Error") if isinstance(response, dict) else None
    if not isinstance(err, dict):
        return None
    return str(err.get("Code", "Unknown")), str(err.get("Message", ""))


class RecoveryMixin:
    def _prepare_recovery(self, ctx, allow_fence_stop):
        iid, host, rec = ctx["instance_id"], ctx["host"], ctx["rec"]
        new_iqn = logic.recovery_iqn(host, iid)

        if rec.get("instanceId") == iid and rec.get("iqn") == new_iqn:
            self._note("recovery already prepared for this instance (retry)")
            luns = self._prod_luns(new_iqn)
        else:
            luns = self._rotate_iqn(ctx, new_iqn, allow_fence_stop)

        self.aws.tag_instance(iid, {"drs-fsxn:mode": "recovery", "drs-fsxn:host": host})
        disks = [{"serial": lun["serial_number"], "sourceSerial": lun["serial_number"], "lun": lun["name"]}
                 for lun in luns]
        return self._plan(ctx, RECOVERY, new_iqn, disks)

    def _rotate_iqn(self, ctx, new_iqn, allow_fence_stop):
        """Fence the old source, then swap the production IQN for new_iqn in every igroup. Returns the LUNs."""
        iid, host, rec = ctx["instance_id"], ctx["host"], ctx["rec"]
        old_iqn = rec["iqn"]
        old_instance = rec.get("instanceId") or ctx["hints"].get("awsInstanceID")
        if old_instance == iid:
            raise FailClosed("host record points to this instance with a different IQN")
        luns = self._prod_luns(old_iqn, new_iqn)
        names = sorted({lun["igroup"] for lun in luns})
        for name in names:  # I-5: one host per IQN, no shared igroups; checked before any change
            self._assert_only_our_initiators(name, self._igroup_members(name), old_iqn, new_iqn,
                                             "; nothing was changed")
        self._fence_old_source(old_instance, old_iqn, allow_fence_stop)
        for name in names:
            self._rotate_igroup(name, old_iqn, new_iqn)
        for name in names:
            final = self._igroup_members(name)
            if final != {new_iqn}:
                raise FailClosed(f"igroup {name} initiators after rotation are {sorted(final)}, "
                                 f"expected only {new_iqn}")
        self.aws.put_param(self.cfg.host_param(host), json.dumps(
            {**rec, "iqn": new_iqn, "instanceId": iid, "previousInstanceId": old_instance,
             "previousIqn": old_iqn, "recoveredAt": int(self.clock())}))
        self._clear_old_sessions(host, old_instance, old_iqn)
        return luns

    @staticmethod
    def _assert_only_our_initiators(name, members, old_iqn, new_iqn, suffix=""):
        extra = members - {old_iqn, new_iqn}
        if extra:
            raise FailClosed(f"igroup {name} holds unexpected initiator(s) {sorted(extra)}; "
                             f"refusing to rotate (possible concurrent recovery){suffix}")

    def _rotate_igroup(self, name, old_iqn, new_iqn):
        g = self.ontap.igroup(self.cfg.svm, name)
        if not g:
            raise FailClosed(f"igroup {name} disappeared during rotation")
        members = self._members(g)
        # Checked again right before the change: it can differ from the check made before the fence.
        self._assert_only_our_initiators(name, members, old_iqn, new_iqn)
        if new_iqn not in members:
            self.ontap.add_igroup_initiator(g["uuid"], new_iqn)
            # No atomic compare-and-set in ONTAP REST: re-read after our add. A foreign initiator
            # now means a concurrent recovery. Undo our add, keep the old IQN, fail closed (#52b).
            now = self._igroup_members(name)
            if now - {old_iqn, new_iqn}:
                self.ontap.remove_igroup_initiator(g["uuid"], new_iqn)
                raise FailClosed(f"igroup {name} gained initiator(s) {sorted(now - {old_iqn, new_iqn})} "
                                 "during rotation (concurrent recovery); rolled back, old IQN kept")
        if old_iqn in members:
            self.ontap.remove_igroup_initiator(g["uuid"], old_iqn)
        self._note(f"G-02/G-23: igroup {name} initiator {old_iqn} -> {new_iqn}")

    def _fence_aws(self, operation, instance, fn, *args, **kwargs):
        """Run an AWS call that the fencing decision depends on; an AWS API error fails closed."""
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            err = _aws_error(e)
            if err is None:
                raise
            code, message = err
            raise FailClosed(
                f"fence: {operation} on old source {instance} failed ({code}: {message}); nothing was changed. "
                "The old source needs the drs-fsxn:host tag and the orchestrator Lambda role must allow "
                "ec2:StopInstances on it") from e

    def _fence_old_source(self, old_instance, old_iqn, allow_fence_stop):
        sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        state = self._fence_aws("DescribeInstances", old_instance, self.aws.instance_state, old_instance) \
            if old_instance else "unknown"
        self._note(f"fence: old={old_instance} state={state} sessions={len(sessions)}")
        if not sessions:
            # IQN rotation is the fence; the old host has no LUN access when it returns (G-23).
            return
        if state in logic.STOPPED_STATES:
            # ONTAP keeps sessions of a stopped host for minutes (lab finding L-22); they cannot carry
            # I/O, and the IQN rotation below removes their LUN access anyway.
            self._note(f"fence: {len(sessions)} stale session(s) from {state} instance; rotating IQN")
            return
        if not allow_fence_stop:
            raise FailClosed(f"old source {old_instance} still has {len(sessions)} iSCSI session(s); "
                             "set allowFenceStop=true (host record or automation parameter) to stop it")
        if old_instance and state != "stopping":  # the stopped states returned above
            self._fence_aws("StopInstances", old_instance, self.aws.stop_instance, old_instance, force=True)
            self._note(f"fence: stop requested for {old_instance}")
        # #152: no wait by default. The forced initiator removal in the rotation is the fence; the old sessions
        # are shut down after it (_clear_old_sessions).
        deadline = self.clock() + self.cfg.fence_wait_seconds
        while sessions and self.clock() < deadline:
            self.sleep(self.cfg.poll_seconds)
            sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        if sessions:
            self._note("fence: sessions still present; forced initiator removal cuts LUN access")

    def _clear_old_sessions(self, host, old_instance, old_iqn):
        """#152: after the fence, shut down every session of the old IQN, then look once more.

        Cleanup and a liveness signal, never the fence (a live initiator logs back in within a second, #151 T6):
        no sessions afterwards means ONTAP's list is accurate at once instead of after about 12 minutes; sessions
        that come back mean the old server is still running. It has no LUN access, so the recovery continues and
        an alert goes out. Any error here is logged and ignored: the forced removal already fenced the old IQN.
        """
        svm = self.cfg.svm
        try:
            found = self.ontap.iscsi_cli_sessions(svm, old_iqn)
            if not found:
                self._note(f"fence: no sessions of {old_iqn} left")
                return
            for s in found:
                self.ontap.shutdown_iscsi_session(svm, s["tpgroup"], s["tsih"])
            self._note(f"fence: shut down {len(found)} session(s) of {old_iqn}")
            self.sleep(self.cfg.session_recheck_seconds)
            back = self.ontap.iscsi_cli_sessions(svm, old_iqn)
        except Exception as e:  # noqa: BLE001 - cleanup only; the fence is already in place
            self._note(f"fence: session cleanup for {old_iqn} skipped ({type(e).__name__}: {e})")
            return
        if not back:
            self._note(f"fence: sessions of {old_iqn} cleared")
            return
        # A forced stop takes longer than the recheck (#160): an old server that is stopping or stopped logs back in
        # for a few seconds and its sessions end with it. Alert only when it is not on its way down. A lookup error
        # keeps the alert.
        try:
            state = self.aws.instance_state(old_instance) if old_instance else "unknown"
        except Exception:  # noqa: BLE001
            state = "unknown"
        if state in logic.GOING_DOWN_STATES:
            self._note(f"fence: old server {old_instance} is {state}; its {len(back)} session(s) end with it")
            return
        msg = (f"Old server {old_instance or 'unknown'} of {host} logged in again as {old_iqn} "
               f"({len(back)} session(s)) after the recovery fenced it. It has no LUN access; stop it.")
        self._note(f"fence: ALERT {msg}")
        self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN {host}: old server still running", msg)
