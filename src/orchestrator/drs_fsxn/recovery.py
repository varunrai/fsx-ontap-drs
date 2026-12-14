"""Recovery workflow: fence the old source, rotate the production IQN, clear its sessions.

A recovery moves the production LUNs to the recovery instance. Each recovery instance gets a new, unique IQN
(<host>-<instance>); swapping the old IQN for it in every igroup that maps the host's LUNs is what fences the old
source: without its IQN in an igroup, it has no LUN access, even if it comes back.

Codes used below:
  I-5   One host per IQN, and no igroup shared with another host.
  G-02  The old source must be fenced: fail closed unless allowFenceStop lets the orchestrator stop it.
  G-23  An old source that returns after the failover: the IQN rotation has removed its LUN access.
  L-22  ONTAP keeps a stopped host's sessions for over ten minutes; they carry no I/O.
  #152  No waiting for the old sessions: the forced initiator removal is the fence; sessions are shut down after.
  #160  A force-stopped server logs back in for a few seconds while it goes down.
"""


from . import logic
from .logic import RECOVERY, FailClosed


def _aws_error(exc):
    """(code, message) when exc is a botocore ClientError, else None.

    Duck-typed, so botocore is not needed to import this module. Only the AWS error code and message are returned.
    """
    response = getattr(exc, "response", None)
    error = response.get("Error") if isinstance(response, dict) else None
    if not isinstance(error, dict):
        return None
    return str(error.get("Code", "Unknown")), str(error.get("Message", ""))


class RecoveryMixin:
    def _prepare_recovery(self, ctx, allow_fence_stop):
        """Fence the old source and give this instance the production LUNs. Returns the plan the guest runs.

        A retry for the same instance (the host record already names it and its IQN) skips the rotation.
        """
        instance_id, host, record = ctx["instance_id"], ctx["host"], ctx["rec"]
        new_iqn = logic.recovery_iqn(host, instance_id)

        if record.get("instanceId") == instance_id and record.get("iqn") == new_iqn:
            self._note("recovery already prepared for this instance (retry)")
            luns = self._prod_luns(new_iqn)
        else:
            luns = self._rotate_iqn(ctx, new_iqn, allow_fence_stop)

        self.aws.tag_instance(instance_id, {"drs-fsxn:mode": "recovery", "drs-fsxn:host": host})
        disks = [{"serial": lun["serial_number"], "sourceSerial": lun["serial_number"], "lun": lun["name"]}
                 for lun in luns]
        return self._plan(ctx, RECOVERY, new_iqn, disks)

    def _rotate_iqn(self, ctx, new_iqn, allow_fence_stop):
        """Fence the old source, then swap the production IQN for new_iqn in every igroup. Returns the LUNs.

        #291: the IQN being rotated in is recorded as pendingIqn (with pendingInstanceId) before any change, so a
        rotation that stopped half-way (the igroups already hold it, the record does not) does not block a recovery
        launched on another instance: its LUN lookup and the I-5 check accept the pending IQN, and the pending
        instance is fenced like the old source.
        """
        instance_id, host, record = ctx["instance_id"], ctx["host"], ctx["rec"]
        old_iqn = record["iqn"]
        old_instance = record.get("instanceId") or ctx["hints"].get("awsInstanceID")
        if old_instance == instance_id:
            raise FailClosed("host record points to this instance with a different IQN")
        pending_iqn, pending_instance = record.get("pendingIqn"), record.get("pendingInstanceId")
        stale = pending_iqn if pending_iqn and pending_iqn not in (old_iqn, new_iqn) else None
        prior = [old_iqn] + ([stale] if stale else [])  # the IQNs this rotation removes
        # All of them and the new one: a retry after a rotation that stopped half-way finds LUNs under each.
        luns = self._prod_luns(*prior, new_iqn)
        igroups = sorted({lun["igroup"] for lun in luns})

        # 1. I-5, checked before any change: every igroup that maps the LUNs holds only these IQNs. #278: read from the
        # LUN maps, not only those that hold the IQNs: another one would keep the LUNs shared with its initiators.
        allowed = set(prior) | {new_iqn}
        for igroup in self._igroups_mapping(luns):
            self._assert_only_our_initiators(igroup, self._igroup_members(igroup), allowed, "; nothing was changed")

        # 2. Record what is about to be rotated in (#291), then fence the old source (G-02) and, after a rotation
        # that stopped half-way, the instance it was for.
        if stale:
            self._note(f"#291: a rotation to {stale} ({pending_instance}) stopped half-way; it is replaced")
        self._update_host_record(host, {"pendingIqn": new_iqn, "pendingInstanceId": instance_id})
        self._fence_old_source(old_instance, old_iqn, allow_fence_stop)
        if stale and pending_instance and pending_instance != instance_id:
            self._fence_old_source(pending_instance, stale, allow_fence_stop)

        # 3. Rotate, then read back: each igroup must now hold the new IQN and nothing else.
        for igroup in igroups:
            self._rotate_igroup(igroup, prior, new_iqn)
        for igroup in igroups:
            final = self._igroup_members(igroup)
            if final != {new_iqn}:
                raise FailClosed(f"igroup {igroup} initiators after rotation are {sorted(final)}, "
                                 f"expected only {new_iqn}")

        # 4. Record the new owner, then shut down the old IQNs' sessions (cleanup, not the fence: #152).
        #    sourceInstanceId: the instance DRS replicates for this host, which stays the original server after the
        #    rotation; the #318 check of later steps and later recoveries accepts it (lab run 12).
        owner = {"iqn": new_iqn, "instanceId": instance_id, "previousInstanceId": old_instance,
                 "previousIqn": old_iqn, "recoveredAt": int(self.clock())}
        source_instance = (ctx.get("hints") or {}).get("awsInstanceID") or record.get("sourceInstanceId")
        if source_instance:
            owner["sourceInstanceId"] = source_instance
        self._update_host_record(host, owner, drop=("pendingIqn", "pendingInstanceId"))
        self._clear_old_sessions(host, old_instance, old_iqn)
        if stale:
            self._clear_old_sessions(host, pending_instance, stale)
        return luns

    @staticmethod
    def _assert_only_our_initiators(igroup, members, allowed, suffix=""):
        """Fail closed when the igroup holds any initiator outside `allowed` (the IQNs being rotated out and in):
        another host, or a concurrent recovery. suffix is appended to the error message."""
        extra = members - set(allowed)
        if extra:
            raise FailClosed(f"igroup {igroup} holds unexpected initiator(s) {sorted(extra)}; "
                             f"refusing to rotate (possible concurrent recovery){suffix}")

    def _rotate_igroup(self, name, old_iqns, new_iqn):
        """In one igroup: add new_iqn, then remove each of old_iqns (G-02/G-23). Each step is skipped when done."""
        allowed = set(old_iqns) | {new_iqn}
        igroup = self.ontap.igroup(self.cfg.svm, name)
        if not igroup:
            raise FailClosed(f"igroup {name} disappeared during rotation")
        members = self._members(igroup)
        # Checked again right before the change: it can differ from the check made before the fence.
        self._assert_only_our_initiators(name, members, allowed)

        if new_iqn not in members:
            self.ontap.add_igroup_initiator(igroup["uuid"], new_iqn)
            # ONTAP REST has no atomic compare-and-set, so read again after the add. A foreign initiator now means a
            # concurrent recovery: undo our add, keep the old IQN and fail closed (#52b).
            current = self._igroup_members(name)
            if current - allowed:
                self.ontap.remove_igroup_initiator(igroup["uuid"], new_iqn)
                raise FailClosed(f"igroup {name} gained initiator(s) {sorted(current - allowed)} "
                                 "during rotation (concurrent recovery); rolled back, old IQN kept")
        for old_iqn in old_iqns:
            if old_iqn in members:
                self.ontap.remove_igroup_initiator(igroup["uuid"], old_iqn)
                self._note(f"G-02/G-23: igroup {name} initiator {old_iqn} -> {new_iqn}")

    # ------------------------------------------------------------------ fencing the old source
    def _fence_aws(self, operation, instance, fn, *args, **kwargs):
        """Run an AWS call that the fencing decision depends on; an AWS API error fails closed.

        Any other exception is raised unchanged.
        """
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            error = _aws_error(e)
            if error is None:
                raise
            code, message = error
            raise FailClosed(
                f"fence: {operation} on old source {instance} failed ({code}: {message}); nothing was changed. "
                "The old source needs the drs-fsxn:host tag and the orchestrator Lambda role must allow "
                "ec2:StopInstances on it") from e

    def _fence_old_source(self, old_instance, old_iqn, allow_fence_stop):
        """G-02: make sure the old source cannot keep using the production LUNs.

        By the iSCSI sessions ONTAP shows for the old IQN:
          none                        nothing to stop: the IQN rotation is the fence (G-23);
          some, old source stopped    stale (L-22): they carry no I/O, and the rotation removes their LUN access;
          some, old source running    fail closed unless allowFenceStop; with it, force-stop the old source.
        Then wait up to fence_wait_seconds (0 by default, #152) for the sessions to end.
        """
        sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        if old_instance:
            state = self._fence_aws("DescribeInstances", old_instance, self.aws.instance_state, old_instance)
        else:
            state = "unknown"
        self._note(f"fence: old={old_instance} state={state} sessions={len(sessions)}")
        if not sessions:
            return
        if state in logic.STOPPED_STATES:
            self._note(f"fence: {len(sessions)} stale session(s) from {state} instance; rotating IQN")
            return
        if not allow_fence_stop:
            raise FailClosed(f"old source {old_instance} still has {len(sessions)} iSCSI session(s); "
                             "set allowFenceStop=true (host record or automation parameter) to stop it")
        if old_instance and state != "stopping":  # the stopped states returned above
            self._fence_aws("StopInstances", old_instance, self.aws.stop_instance, old_instance, force=True)
            self._note(f"fence: stop requested for {old_instance}")

        # #152: no wait by default. The forced initiator removal in the rotation is the fence; the old sessions are
        # shut down after it (_clear_old_sessions).
        deadline = self.clock() + self.cfg.fence_wait_seconds
        while sessions and self.clock() < deadline:
            self.sleep(self.cfg.poll_seconds)
            sessions = logic.sessions_for_iqn(self.ontap.iscsi_sessions(self.cfg.svm), old_iqn)
        if sessions:
            self._note("fence: sessions still present; forced initiator removal cuts LUN access")

    def _clear_old_sessions(self, host, old_instance, old_iqn):
        """#152: after the fence, shut down every session of the old IQN, then look once more.

        This is cleanup and a liveness signal, never the fence (a live initiator logs back in within a second,
        #151 T6). No sessions afterwards means ONTAP's list is accurate at once instead of after about 12 minutes.
        Sessions that come back mean the old server is still running: it has no LUN access, so the recovery goes on
        and an alert goes out. Any error here is noted and ignored: the forced removal already fenced the old IQN.
        """
        svm = self.cfg.svm
        try:
            found = self.ontap.iscsi_cli_sessions(svm, old_iqn)
            if not found:
                self._note(f"fence: no sessions of {old_iqn} left")
                return
            for session in found:
                self.ontap.shutdown_iscsi_session(svm, session["tpgroup"], session["tsih"])
            self._note(f"fence: shut down {len(found)} session(s) of {old_iqn}")
            self.sleep(self.cfg.session_recheck_seconds)
            back = self.ontap.iscsi_cli_sessions(svm, old_iqn)
        except Exception as e:  # noqa: BLE001 - cleanup only; the fence is already in place
            self._note(f"fence: session cleanup for {old_iqn} skipped ({type(e).__name__}: {e})")
            return
        if not back:
            self._note(f"fence: sessions of {old_iqn} cleared")
            return

        # #160: a forced stop takes longer than the recheck. An old server that is stopping or stopped logs back in
        # for a few seconds, and its sessions end with it. Alert only when it is not on its way down; a failed lookup
        # keeps the alert.
        try:
            state = self.aws.instance_state(old_instance) if old_instance else "unknown"
        except Exception:  # noqa: BLE001
            state = "unknown"
        if state in logic.GOING_DOWN_STATES:
            self._note(f"fence: old server {old_instance} is {state}; its {len(back)} session(s) end with it")
            return
        message = (f"Old server {old_instance or 'unknown'} of {host} logged in again as {old_iqn} "
                   f"({len(back)} session(s)) after the recovery fenced it. It has no LUN access; stop it.")
        self._note(f"fence: ALERT {message}")
        self.aws.notify(self.cfg.sns_topic, f"DRS-FSxN {host}: old server still running", message)
