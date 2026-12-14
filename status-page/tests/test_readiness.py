"""Unit tests for the readiness evaluator (stdlib unittest; pure functions, no AWS).

Run: python3 -m unittest discover -s status-page/tests
"""

import copy
import datetime as dt
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import readiness  # noqa: E402

NOW = dt.datetime(2025, 1, 10, 12, 0, tzinfo=dt.timezone.utc)
SRC, SID = "i-0aaaaaaaaaaaaaaaa", "s-0bbbbbbbbbbbbbbbb"
DR_SUBNET, PROD_SUBNET = "subnet-0aaaaaaaaaaaaaaaa", "subnet-0bbbbbbbbbbbbbbbb"
CFG = {"securityGroups": {"isolated": ["sg-iso"], "drill": ["sg-drill"], "prod": ["sg-prod"]},
       "drSubnetId": DR_SUBNET, "recoveryProfile": "drs-fsxn-recovery", "postLaunchDoc": "drs-fsxn-PostLaunchTrigger",
       "drillMaxAgeDays": 30, "progressStaleHours": 2}


def iso(delta):
    return (NOW - delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def drill_job(days_ago, ok=True, sid=SID):
    return {"jobID": "drsjob-0cccccccccccccccc", "type": "LAUNCH", "initiatedBy": "START_DRILL", "status": "COMPLETED",
            "creationDateTime": iso(dt.timedelta(days=days_ago)),
            "participatingServers": [{"sourceServerID": sid, "launchStatus": "LAUNCHED",
                                      "launchActionsStatus": {"runs": [{"status": "SUCCEEDED" if ok else "FAILED"}]}}]}


def running_drill(minutes_ago, launch="PENDING", runs=None, sid=SID):
    """A DRS drill job that has not completed yet (what DRS returns while it converts, boots and runs actions)."""
    srv = {"sourceServerID": sid, "launchStatus": launch}
    if runs is not None:
        srv["launchActionsStatus"] = {"runs": [{"status": r} for r in runs]}
    return {"jobID": "drsjob-0eeeeeeeeeeeeeeee", "type": "LAUNCH", "initiatedBy": "START_DRILL", "status": "STARTED",
            "creationDateTime": iso(dt.timedelta(minutes=minutes_ago)), "participatingServers": [srv]}


def launched_job(minutes_ago, run_status=None, ssm=None, launch="LAUNCHED", reason=None, ended_ago=None, sid=SID):
    """What DRS returns for a drill after the instance is launched: the job is COMPLETED, but the post-launch run
    has no status until DRS starts it (found on the live lab)."""
    run = {"action": {"name": "FSxN attach LUNs"}}
    if run_status is not None:
        run["status"] = run_status
    if reason is not None:
        run["failureReason"] = reason
    status = {"runs": [run]}
    if ssm is not None:
        status["ssmAgentDiscoveryDatetime"] = ssm
    end = dt.timedelta(minutes=minutes_ago if ended_ago is None else ended_ago)
    return {"jobID": "drsjob-0eeeeeeeeeeeeeeee", "type": "LAUNCH", "initiatedBy": "START_DRILL", "status": "COMPLETED",
            "creationDateTime": iso(dt.timedelta(minutes=minutes_ago)), "endDateTime": iso(end),
            "participatingServers": [{"sourceServerID": sid, "launchStatus": launch, "launchActionsStatus": status}]}


def progress(status="done", step=4, updated=dt.timedelta(minutes=1), pf="pass"):
    return {"v": 1, "host": "APP01", "instanceId": SRC, "status": status, "step": step,
            "stepName": ["preflight", "agent", "record", "launch"][step - 1],
            "startedAt": iso(dt.timedelta(minutes=30)), "updatedAt": iso(updated), "error": None,
            "preflight": {"at": iso(dt.timedelta(minutes=29)), "result": pf,
                          "checks": [["fsx_multi_az", "PASS", "MULTI_AZ_1"]]}}


def locked_snap(name, age, lock=dt.timedelta(days=2)):
    """An ONTAP snapshot record as the collector reads it: created `age` ago, locked for `lock` from now."""
    return {"name": name, "create_time": iso(age), "snaplock_expiry_time": iso(-lock) if lock is not None else None}


def backup_test(days_ago=2, result="pass", reason=None):
    rec = {"recoveryPoint": "arn:aws:backup:ap-southeast-1:123456789012:recovery-point:rp-1",
           "restoredAt": iso(dt.timedelta(days=days_ago)), "seconds": 900, "result": result}
    if reason:
        rec["reason"] = reason
    return rec


def ready_inputs():
    return {
        "host": "APP01", "drState": "protected", "progress": progress(),
        "record": {"hostname": "APP01", "iqn": "iqn.1991-05.com.microsoft:app01", "instanceId": SRC,
                   "lastVerifiedGood": {"snapshot": "drsfsxn_ladder.1", "createTime": iso(dt.timedelta(days=3, hours=1)),
                                        "verifiedAt": iso(dt.timedelta(days=3)), "lockUntil": iso(-dt.timedelta(days=4))}},
        "volumes": ["app01_data"],
        "snapshots": {"app01_data": [locked_snap("drsfsxn_ladder.2", dt.timedelta(minutes=20))]},
        "backupTests": {"app01_data": backup_test(2)},
        "sourceServer": {"sourceServerID": SID, "replicationDirection": "FAILOVER",
                         "sourceProperties": {"identificationHints": {"awsInstanceID": SRC}},
                         "dataReplicationInfo": {"dataReplicationState": "CONTINUOUS", "lagDuration": "PT4S",
                                                 "replicatedDisks": [{"deviceName": "disk0"}]}},
        "productionInstance": {"InstanceId": SRC, "SubnetId": PROD_SUBNET,
                               "Tags": [{"Key": "drs-fsxn:host", "Value": "APP01"}]},
        "launchConfig": {"postLaunchEnabled": True, "copyPrivateIp": False, "launchDisposition": "STARTED",
                         "targetInstanceTypeRightSizingMethod": "NONE", "ec2LaunchTemplateID": "lt-0123456789abcdef0"},
        "launchActions": [{"name": "FSxN attach LUNs", "active": True, "optional": False,
                           "actionCode": "drs-fsxn-PostLaunchTrigger"}],
        "replicationConfig": {"autoReplicateNewDisks": False},
        "launchTemplate": {"NetworkInterfaces": [{"DeviceIndex": 0, "SubnetId": DR_SUBNET, "Groups": ["sg-iso"]}],
                           "IamInstanceProfile": {"Name": "drs-fsxn-recovery"}, "MetadataOptions": {"HttpTokens": "required"}},
        "drillJobs": [drill_job(3)],
        "unknown": set(),
    }


def run(inp=None, cfg=None):
    return readiness.evaluate(inp or ready_inputs(), cfg or CFG, NOW)


def check(res, cid):
    return next(c for c in res["checks"] if c["id"] == cid)


class AutoReplicateNewDisksTest(unittest.TestCase):
    """Issue 131: with autoReplicateNewDisks on, a LUN attached after the agent install is replicated like a boot disk."""

    def test_flag_on_warns_with_the_command_that_turns_it_off(self):
        inp = ready_inputs()
        inp["replicationConfig"] = {"autoReplicateNewDisks": True}
        c = check(run(inp), "agent")
        self.assertEqual(c["status"], "warn")
        self.assertIn("new disks", c["text"])
        self.assertIn(f"--source-server-id {SID} --no-auto-replicate-new-disks", c["fix"])

    def test_flag_off_passes(self):
        self.assertEqual(check(run(), "agent")["status"], "pass")

    def test_unreadable_configuration_is_not_a_warning(self):
        """No data is not 'on': a failed read must not raise a false alarm."""
        for cfg in (None, {}, {"autoReplicateNewDisks": None}):
            inp = ready_inputs()
            inp["replicationConfig"] = cfg
            self.assertEqual(check(run(inp), "agent")["status"], "pass", cfg)

    def test_extra_disks_already_replicating_stay_critical(self):
        inp = ready_inputs()
        inp["replicationConfig"] = {"autoReplicateNewDisks": True}
        inp["sourceServer"]["dataReplicationInfo"]["replicatedDisks"] = [{"deviceName": "c:0"}, {"deviceName": "f:0"}]
        c = check(run(inp), "agent")
        self.assertEqual(c["status"], "crit")
        self.assertIn("install-drs-agent.sh", c["fix"])  # the reinstall remedy, not the flag

    def test_host_state_is_warn_not_ready(self):
        inp = ready_inputs()
        inp["replicationConfig"] = {"autoReplicateNewDisks": True}
        self.assertEqual(run(inp)["state"], "warn")


class ReadinessTest(unittest.TestCase):
    def test_all_pass_is_ready(self):
        res = run()
        self.assertEqual(res["state"], "ready")
        self.assertEqual([c["id"] for c in res["checks"]], list(readiness.CHECK_IDS))
        self.assertEqual({c["status"] for c in res["checks"]}, {"pass"}, res["checks"])
        self.assertEqual(len(readiness.CHECK_IDS), 13)
        self.assertTrue(all(c["label"] == readiness.LABELS[c["id"]] for c in res["checks"]))

    def test_two_disks_crit(self):
        inp = ready_inputs()
        inp["sourceServer"]["dataReplicationInfo"]["replicatedDisks"] = [{"deviceName": "d0"}, {"deviceName": "d1"}]
        res = run(inp)
        self.assertEqual(check(res, "agent")["status"], "crit")
        self.assertIn("install-drs-agent.sh", check(res, "agent")["fix"])
        self.assertEqual(res["state"], "drift")

    def test_replication_states(self):
        for state, extra, want in (("CONTINUOUS", {}, "pass"), ("STALLED", {}, "crit"), ("DISCONNECTED", {}, "crit"),
                                   ("CONTINUOUS", {"lagDuration": "PT301S"}, "warn")):
            inp = ready_inputs()
            inp["sourceServer"]["dataReplicationInfo"].update({"dataReplicationState": state, **extra})
            self.assertEqual(check(run(inp), "replication")["status"], want, (state, extra))
        inp = ready_inputs()
        inp["sourceServer"]["dataReplicationInfo"].update({"dataReplicationState": "INITIAL_SYNC", "replicatedDisks": [
            {"deviceName": "d0", "totalStorageBytes": 100, "replicatedStorageBytes": 40}]})
        c = check(run(inp), "replication")
        self.assertEqual(c["status"], "running")  # syncing is expected, not a warning (#104)
        self.assertIn("40%", c["text"])
        self.assertEqual(c["progress"]["pct"], 40)
        inp["sourceServer"]["dataReplicationInfo"]["dataReplicationState"] = "PAUSED"
        self.assertEqual(check(run(inp), "replication")["status"], "warn")

    @staticmethod
    def sync_inputs(state="CREATING_SNAPSHOT", **disk):
        inp = ready_inputs()
        d = {"deviceName": "d0", "totalStorageBytes": 37580963840, "replicatedStorageBytes": 37580963840,
             "backloggedStorageBytes": 17939038208}
        d.update(disk)
        inp["sourceServer"]["dataReplicationInfo"].update({"dataReplicationState": state, "replicatedDisks": [d]})
        return inp

    def test_progress_uses_the_backlog(self):
        """#104: DRS reports replicated == total while a backlog is still waiting (real values from the lab)."""
        c = check(run(self.sync_inputs()), "replication")
        self.assertEqual(c["status"], "running")
        self.assertEqual(c["progress"]["pct"], 52)  # (total - backlog) / total, not 100 %
        self.assertIn("52%", c["text"])
        self.assertIn("creating snapshot", c["text"])
        self.assertEqual(c["progress"]["phase"], "creating snapshot")
        done = check(run(self.sync_inputs(backloggedStorageBytes=0)), "replication")
        self.assertEqual(done["progress"]["pct"], 100)

    def test_progress_eta(self):
        inp = self.sync_inputs()
        inp["sourceServer"]["dataReplicationInfo"]["etaDateTime"] = (NOW + dt.timedelta(minutes=22, seconds=20)).isoformat()
        c = check(run(inp), "replication")
        self.assertIn("about 22 min left", c["text"])
        self.assertEqual(c["progress"]["etaMinutes"], 22)
        inp["sourceServer"]["dataReplicationInfo"]["etaDateTime"] = (NOW - dt.timedelta(minutes=5)).isoformat()
        self.assertNotIn("left", check(run(inp), "replication")["text"])  # a past ETA is not shown

    def test_initiating_phase_comes_from_the_steps(self):
        inp = ready_inputs()
        inp["sourceServer"]["dataReplicationInfo"] = {"dataReplicationState": "INITIATING", "dataReplicationInitiation": {"steps": [
            {"name": "CREATE_SECURITY_GROUP", "status": "SUCCEEDED"}, {"name": "LAUNCH_REPLICATION_SERVER", "status": "IN_PROGRESS"},
            {"name": "BOOT_REPLICATION_SERVER", "status": "NOT_STARTED"}]}}
        c = check(run(inp), "replication")
        self.assertEqual(c["status"], "running")
        self.assertEqual(c["progress"]["phase"], "launching replication server")
        self.assertIsNone(c["progress"]["pct"])
        self.assertIn("launching replication server", c["text"])

    def test_syncing_host_state_and_no_false_alarms(self):
        res = run(self.sync_inputs("INITIAL_SYNC", replicatedStorageBytes=18000000000, backloggedStorageBytes=0))
        self.assertEqual(res["state"], "syncing")
        self.assertEqual(check(res, "replication")["progress"]["pct"], 47)
        inp = self.sync_inputs("INITIAL_SYNC", replicatedStorageBytes=18000000000, backloggedStorageBytes=0)
        inp["drillJobs"] = []
        res = run(inp)
        self.assertEqual(res["state"], "syncing")
        self.assertEqual(check(res, "lastDrill")["status"], "pending")  # nothing to drill until replication is continuous
        self.assertEqual(check(run(self.sync_inputs()), "lastDrill")["status"], "pass")  # an existing drill still counts
        inp["sourceServer"]["dataReplicationInfo"]["dataReplicationState"] = "STALLED"
        self.assertEqual(run(inp)["state"], "drift")  # a stalled sync is still a problem

    def test_tag_missing_crit(self):
        inp = ready_inputs()
        inp["productionInstance"]["Tags"] = []
        self.assertEqual(check(run(inp), "tag")["status"], "crit")
        inp["productionInstance"]["Tags"] = [{"Key": "drs-fsxn:host", "Value": "OTHER"}]
        self.assertEqual(check(run(inp), "tag")["status"], "crit")

    def test_record_mismatch_crit(self):
        inp = ready_inputs()
        inp["record"]["instanceId"] = "i-0cccccccccccccccc"
        self.assertEqual(check(run(inp), "record")["status"], "crit")
        inp["record"] = None
        self.assertEqual(check(run(inp), "record")["status"], "crit")

    def test_launch_template_rules(self):
        muts = [lambda t: t["NetworkInterfaces"][0].update(Groups=["sg-iso", "sg-prod"]),
                lambda t: t["NetworkInterfaces"][0].update(SubnetId="subnet-0cccccccccccccccc"),
                lambda t: t.update(IamInstanceProfile={"Name": "other"}),
                lambda t: t.update(MetadataOptions={"HttpTokens": "optional"})]
        for m in muts:
            inp = ready_inputs()
            m(inp["launchTemplate"])
            c = check(run(inp), "launchTemplate")
            self.assertEqual(c["status"], "crit", inp["launchTemplate"])
            self.assertIn("scripts/configure-drs.sh", c["fix"])
            self.assertIn("DRS_FSXN_HOST=APP01", c["fix"])
        inp = ready_inputs()
        inp["launchTemplate"]["IamInstanceProfile"] = {"Arn": "arn:aws:iam::123456789012:instance-profile/drs-fsxn-recovery"}
        self.assertEqual(check(run(inp), "launchTemplate")["status"], "pass")

    def test_launch_config_rules(self):
        inp = ready_inputs()
        inp["launchConfig"]["postLaunchEnabled"] = False
        self.assertEqual(check(run(inp), "launchConfig")["status"], "crit")
        inp = ready_inputs()
        inp["launchConfig"]["targetInstanceTypeRightSizingMethod"] = "BASIC"
        self.assertEqual(check(run(inp), "launchConfig")["status"], "warn")

    def test_post_launch_action_rules(self):
        for mut in ({"active": False}, {"optional": True}, {"actionCode": "AWS-Something"}, None):
            inp = ready_inputs()
            if mut is None:
                inp["launchActions"] = []
            else:
                inp["launchActions"][0].update(mut)
            self.assertEqual(check(run(inp), "postLaunch")["status"], "crit", mut)

    def test_last_drill(self):
        for jobs, want in (([drill_job(3)], "pass"), ([drill_job(31)], "warn"), ([], "untested"),
                           ([drill_job(10), drill_job(2, ok=False)], "crit"),
                           ([drill_job(2, sid="s-0ffffffffffffffff")], "untested")):
            inp = ready_inputs()
            inp["drillJobs"] = jobs
            self.assertEqual(check(run(inp), "lastDrill")["status"], want, jobs)

    def test_drill_in_progress_is_running_with_phase_and_elapsed(self):
        """A drill that has started but not finished: not 'not drilled', not the old result."""
        cases = (("PENDING", None, "converting"), ("IN_PROGRESS", None, "launching"),
                 ("LAUNCHED", ["IN_PROGRESS"], "post-launch"))
        for launch, runs, word in cases:
            inp = ready_inputs()
            inp["drillJobs"] = [drill_job(3), running_drill(15, launch, runs)]  # an older success must not hide it
            res = run(inp)
            c = check(res, "lastDrill")
            self.assertEqual(c["status"], "running", launch)
            self.assertIn(word, c["text"])
            self.assertIn("15 min elapsed", c["text"])
            self.assertEqual(c["progress"]["elapsedMinutes"], 15)
            self.assertEqual(c["progress"]["etaMinutes"], 13)  # a typical drill takes about 28 min
            self.assertEqual(res["state"], "drilling")
        inp = ready_inputs()
        inp["drillJobs"] = [running_drill(40)]
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "running")
        self.assertNotIn("left", c["text"])  # slower than usual: no countdown

    def test_drill_running_for_a_never_drilled_host_is_not_untested(self):
        inp = ready_inputs()
        inp["drillJobs"] = [running_drill(5)]
        self.assertEqual(check(run(inp), "lastDrill")["status"], "running")

    def test_other_servers_and_stale_drill_jobs_are_ignored(self):
        inp = ready_inputs()
        inp["drillJobs"] = [running_drill(5, sid="s-0ffffffffffffffff")]
        self.assertEqual(check(run(inp), "lastDrill")["status"], "untested")
        inp["drillJobs"] = [running_drill(60 * 7)]  # stuck for 7 hours: not an active drill
        self.assertEqual(check(run(inp), "lastDrill")["status"], "untested")

    def test_syncing_outranks_drilling_and_a_crit_outranks_both(self):
        inp = self.sync_inputs()
        inp["drillJobs"] = [running_drill(5)]
        self.assertEqual(run(inp)["state"], "syncing")
        inp = ready_inputs()
        inp["drillJobs"] = [running_drill(5)]
        inp["launchTemplate"]["MetadataOptions"] = {"HttpTokens": "optional"}
        self.assertEqual(run(inp)["state"], "drift")

    def test_launched_drill_waiting_for_the_post_launch_action_is_in_progress_not_failed(self):
        """The live-lab bug: job COMPLETED + LAUNCHED + run with no status yet was reported as 'last drill failed'."""
        cases = ((None, None, "SSM agent"), (None, iso(dt.timedelta(minutes=2)), "starting the post-launch action"),
                 ("IN_PROGRESS", iso(dt.timedelta(minutes=3)), "running the post-launch action"))
        for run_status, ssm, word in cases:
            inp = ready_inputs()
            inp["drillJobs"] = [drill_job(3), launched_job(6, run_status, ssm, ended_ago=5)]
            res = run(inp)
            c = check(res, "lastDrill")
            self.assertEqual(c["status"], "running", (run_status, ssm))
            self.assertIn(word, c["text"])
            self.assertEqual(c["progress"]["elapsedMinutes"], 6)
            self.assertEqual(res["state"], "drilling")
            self.assertNotIn("failed", c["text"])

    def test_launched_drill_with_a_finished_action_passes(self):
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(20, "SUCCEEDED")]
        self.assertEqual(check(run(inp), "lastDrill")["status"], "pass")

    def test_a_drs_action_failure_with_a_recorded_attach_passes(self):
        """Lab run 12: DRS's run was ended by the restart after its post-launch conversion; the attach passed."""
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(20, "FAILED")]
        inp["record"]["lastDrill"] = {"jobId": "drsjob-0eeeeeeeeeeeeeeee", "instanceId": "i-0bbbbbbbbbbbbbbbb",
                                      "status": "Success", "at": iso(dt.timedelta(minutes=8))}
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "pass")
        self.assertIn("the attach passed", c["text"])
        # another drill's record, or no record, keeps DRS's verdict
        for noted in ({"jobId": "drsjob-0cccccccccccccccc", "status": "Success"},
                      {"jobId": "drsjob-0eeeeeeeeeeeeeeee", "status": "Failed"}, "Success", None):
            inp["record"]["lastDrill"] = noted
            self.assertEqual(check(run(inp), "lastDrill")["status"], "crit", noted)

    def test_failed_drill_shows_the_reason(self):
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(20, "FAILED", reason="Command exited with 1: iSCSI login refused")]
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "crit")
        self.assertIn("post-launch action", c["text"])
        self.assertIn("iSCSI login refused", c["text"])
        inp["drillJobs"] = [launched_job(20, "FAILED")]  # DRS gave no reason: say where to look
        self.assertIn("AttachLuns", check(run(inp), "lastDrill")["text"])
        inp["drillJobs"] = [launched_job(20, None, launch="FAILED")]
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "crit")
        self.assertIn("launch failed", c["text"])

    def test_post_launch_action_that_never_starts_is_a_stalled_drill(self):
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(40, None, ended_ago=35)]
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "crit")
        self.assertIn("did not start", c["text"])
        self.assertIn("35 min", c["text"])
        self.assertEqual(run(inp)["state"], "drift")

    def test_a_post_launch_run_stuck_past_the_active_window_is_not_a_success(self):  # #289
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(7 * 60, "IN_PROGRESS", ended_ago=7 * 60 - 5)]
        c = check(run(inp), "lastDrill")
        self.assertEqual(c["status"], "crit")
        self.assertIn("never finished", c["text"])
        self.assertNotIn("succeeded", c["text"])
        self.assertEqual(run(inp)["state"], "drift")
        inp["drillJobs"] = [launched_job(5 * 60, "IN_PROGRESS", ended_ago=5 * 60 - 5)]  # still inside the window
        self.assertEqual(check(run(inp), "lastDrill")["status"], "running")

    def test_never_drilled_is_untested_not_a_warning(self):
        """A host that has never been drilled is unproven, not wrong: its own state, with the command to start."""
        inp = ready_inputs()
        inp["drillJobs"] = []
        res = run(inp)
        c = check(res, "lastDrill")
        self.assertEqual(c["status"], "untested")
        self.assertIn("not drilled yet", c["text"])
        self.assertIn("scripts/drs-test.sh drill", c["fix"])
        self.assertEqual(res["state"], "untested")  # everything else is correct
        self.assertNotIn("warn", {x["status"] for x in res["checks"]})

    def test_expected_preflight_agent_warning_does_not_hold_the_host_in_warn(self):
        """Preflight runs before onboarding installs the DRS agent, so a fresh onboarding always records
        'drs_agent WARN'; the live DRS agent check covers it. Other warnings are still real."""
        inp = ready_inputs()
        inp["drillJobs"] = []
        inp["progress"]["preflight"] = {"at": iso(dt.timedelta(minutes=29)), "result": "warn",
                                        "checks": [["fsx_multi_az", "PASS", "MULTI_AZ_1"], ["drs_agent", "WARN", "not installed yet"]]}
        res = run(inp)
        self.assertEqual(check(res, "preflight")["status"], "pass")
        self.assertEqual(res["state"], "untested")
        inp["progress"]["preflight"]["checks"].append(["iscsi_sessions", "WARN", "1 session to LIF 2"])
        res = run(inp)
        self.assertEqual(check(res, "preflight")["status"], "warn")
        self.assertIn("iscsi_sessions", check(res, "preflight")["text"])
        self.assertNotIn("drs_agent", check(res, "preflight")["text"])
        self.assertEqual(res["state"], "warn")
        inp["progress"]["preflight"]["checks"] = [["drs_agent", "FAIL", "replication stalled"]]
        inp["progress"]["preflight"]["result"] = "fail"
        self.assertEqual(check(run(inp), "preflight")["status"], "crit")  # a failure is never ignored

    def test_overdue_drill_is_a_warning(self):
        inp = ready_inputs()
        inp["drillJobs"] = [drill_job(40)]
        res = run(inp)
        c = check(res, "lastDrill")
        self.assertEqual(c["status"], "warn")
        self.assertIn("overdue", c["text"])
        self.assertEqual(res["state"], "warn")

    def test_a_warning_outranks_untested(self):
        inp = ready_inputs()
        inp["drillJobs"] = []
        inp["sourceServer"]["dataReplicationInfo"]["lagDuration"] = "PT301S"
        self.assertEqual(run(inp)["state"], "warn")
        inp["launchTemplate"]["MetadataOptions"] = {"HttpTokens": "optional"}
        self.assertEqual(run(inp)["state"], "drift")

    def test_onboarding_pending(self):
        inp = ready_inputs()
        inp.update(progress=progress("running", 2), sourceServer=None, launchConfig=None, launchActions=None,
                   launchTemplate=None, record=None, drillJobs=[], drState="unprotected")
        inp["productionInstance"]["Tags"] = []
        res = run(inp)
        self.assertEqual(res["state"], "onboarding")
        self.assertEqual(check(res, "preflight")["status"], "pass")
        self.assertEqual(check(res, "agent")["status"], "running")
        for cid in ("replication", "tag", "record", "launchTemplate", "launchConfig", "postLaunch", "lastDrill"):
            self.assertEqual(check(res, cid)["status"], "pending", cid)
        self.assertEqual(res["progress"]["step"], 2)

    def test_hosted_page_hides_free_text(self):  # #324
        hosted = {**CFG, "hideFreeText": True}
        secret = "ONTAP said: svm_prod volume vol_secret_data"
        inp = ready_inputs()
        inp["drillJobs"] = [launched_job(20, "FAILED", reason=secret)]
        c = check(run(inp, hosted), "lastDrill")
        self.assertEqual(c["status"], "crit")
        self.assertNotIn("svm_prod", c["text"])
        self.assertIn("not shown on the hosted page", c["text"])
        self.assertIn(secret, check(run(inp), "lastDrill")["text"])  # the local page still shows it
        inp = ready_inputs()
        inp["progress"] = progress("failed", 1, pf="fail")
        inp["progress"]["error"] = f"Lambda returned FunctionError: {secret}"
        self.assertNotIn("svm_prod", run(inp, hosted)["progress"]["error"])
        self.assertIn("svm_prod", run(inp)["progress"]["error"])
        inp = ready_inputs()
        inp["backupTests"] = {"app01_data": backup_test(1, "fail", secret)}
        c = check(run(inp, hosted), "backup")
        self.assertEqual(c["status"], "warn")
        self.assertNotIn("svm_prod", c["text"])
        self.assertIn("fail", c["text"])

    def test_progress_failed(self):
        inp = ready_inputs()
        inp["progress"] = progress("failed", 1, pf="fail")
        inp["progress"]["error"] = "preflight reported a FAIL"
        res = run(inp)
        self.assertEqual(res["state"], "failed")
        self.assertEqual(check(res, "preflight")["status"], "crit")

    def test_stale_progress(self):
        inp = ready_inputs()
        inp["progress"] = progress("running", 3, updated=dt.timedelta(hours=3))
        res = run(inp)
        self.assertEqual(res["state"], "warn")
        self.assertTrue(res["progress"]["stale"])
        self.assertIn("stopped reporting", check(res, "tag")["text"])
        self.assertEqual(check(res, "preflight")["status"], "pass")  # real preflight result stays visible

    def test_stale_progress_mid_onboarding_is_warn_not_drift(self):
        """Final review I-2: a run that stopped at step 2 (no source server yet) is warn, not drift."""
        inp = ready_inputs()
        inp.update(progress=progress("running", 2, updated=dt.timedelta(hours=3)), sourceServer=None,
                   launchConfig=None, launchActions=None, launchTemplate=None, record=None, drillJobs=[],
                   drState="unprotected")
        inp["productionInstance"]["Tags"] = []
        res = run(inp)
        self.assertEqual(res["state"], "warn")
        self.assertNotIn("crit", {c["status"] for c in res["checks"]}, res["checks"])
        self.assertEqual(check(res, "agent")["status"], "warn")
        self.assertIn("stopped reporting at step 2", check(res, "agent")["text"])
        for cid in ("replication", "tag", "record", "launchTemplate", "launchConfig", "postLaunch", "lastDrill"):
            self.assertEqual(check(res, cid)["status"], "pending", cid)

    def test_null_identification_hints_do_not_raise(self):
        """Final review M-4 (re-graded): identificationHints null must not fail the evaluation."""
        inp = ready_inputs()
        inp["sourceServer"]["sourceProperties"]["identificationHints"] = None
        self.assertEqual(check(run(inp), "record")["status"], "pass")

    def test_failed_over_is_na(self):
        inp = ready_inputs()
        inp["drState"] = "recovered"
        inp["sourceServer"]["dataReplicationInfo"]["dataReplicationState"] = "DISCONNECTED"
        inp["launchActions"] = []
        res = run(inp)
        self.assertEqual(res["state"], "failed-over")
        for cid in ("replication", "launchTemplate", "launchConfig", "postLaunch", "lastDrill"):
            self.assertEqual(check(res, cid)["status"], "na", cid)
        # lab run 12: a drill would make DRS terminate the recovery instance; the check says so instead of asking
        self.assertIn("no drill until failback", check(res, "lastDrill")["text"])
        self.assertEqual(check(res, "lastDrill")["fix"], "")  # no "start a drill" fix offered
        self.assertEqual(check(res, "tag")["status"], "pass")
        self.assertEqual(check(res, "record")["status"], "pass")

    def test_failback_subnet(self):
        inp = ready_inputs()
        inp["sourceServer"]["replicationDirection"] = "FAILBACK"
        inp["drState"] = "protected"  # template points at production while failing back
        inp["launchTemplate"]["NetworkInterfaces"][0]["SubnetId"] = PROD_SUBNET
        self.assertEqual(check(run(inp), "launchTemplate")["status"], "pass")
        inp["sourceServer"]["replicationDirection"] = "FAILOVER"
        self.assertEqual(check(run(inp), "launchTemplate")["status"], "crit")

    def test_unknown_inputs(self):
        inp = ready_inputs()
        inp["launchTemplate"] = None
        inp["unknown"] = {"launchTemplate"}
        res = run(inp)
        self.assertEqual(check(res, "launchTemplate")["status"], "unknown")
        self.assertEqual(check(res, "postLaunch")["status"], "pass")
        self.assertEqual(res["state"], "warn")

    def test_missing_expected_config_is_unknown(self):
        cfg = copy.deepcopy(CFG)
        cfg.pop("recoveryProfile")
        self.assertEqual(check(run(cfg=cfg), "launchTemplate")["status"], "unknown")

    def test_bad_progress_record_is_unknown(self):
        self.assertIsNone(readiness.parse_progress("{bad"))
        self.assertIsNone(readiness.parse_progress('{"v": 2, "status": "done"}'))
        self.assertIsNone(readiness.parse_progress(None))
        self.assertIsNone(readiness.parse_progress("[]"))
        self.assertEqual(readiness.parse_progress(json.dumps(progress()))["status"], "done")
        inp = ready_inputs()
        inp["progress"] = None
        c = check(run(inp), "preflight")
        self.assertEqual(c["status"], "pending")
        self.assertIn("no progress record", c["text"])
        self.assertEqual(run(inp)["state"], "ready")


class RestorePointChecksTest(unittest.TestCase):
    """#180/#186: the locked snapshot ladder, the verified restore point, the AWS Backup restore test, an anomaly."""

    # ---- ladder
    def test_ladder_passes_with_a_recent_locked_snapshot_on_every_volume(self):
        c = check(run(), "ladder")
        self.assertEqual(c["status"], "pass")
        self.assertIn("20 min", c["text"])

    def test_ladder_drift_is_critical_with_the_problems_and_the_onboard_fix(self):
        # #202: ladder_check recorded that the shared policy no longer gives the host its baseline.
        inp = ready_inputs()
        inp["record"]["ladderDrift"] = {"since": iso(dt.timedelta(hours=2)),
                                        "problems": ["hourly: retention 1 h, baseline 24 h"]}
        c = check(run(inp), "ladder")
        self.assertEqual(c["status"], "crit")
        self.assertIn("hourly: retention 1 h, baseline 24 h", c["text"])
        self.assertIn("onboard.sh", c.get("fix") or "")

    def test_fixes_name_the_file_system_when_the_backend_has_a_registry_name(self):
        # #245: with several file systems on one orchestrator, onboard.sh, drs-test.sh settings and
        # backup-restore-test.sh refuse a command that names none
        cfg = {**CFG, "registryName": "secondary"}
        inp = ready_inputs()
        inp["record"]["ladderDrift"] = {"since": iso(dt.timedelta(hours=2)),
                                        "problems": ["hourly: retention 1 h, baseline 24 h"]}
        inp["backupTests"] = {"app01_data": backup_test(31)}
        res = run(inp, cfg)
        self.assertIn("scripts/onboard.sh --backend secondary --instance-id", check(res, "ladder")["fix"])
        self.assertIn("scripts/backup-restore-test.sh --backend secondary --volume-id", check(res, "backup")["fix"])
        inp = ready_inputs()
        inp["volumes"] = ["app01_data", "app01_log"]
        inp["snapshots"]["app01_log"] = [locked_snap("drsfsxn_ladder.1", dt.timedelta(minutes=5))]
        self.assertIn("scripts/drs-test.sh --backend secondary settings", check(run(inp, cfg), "ladder")["fix"])
        inp = ready_inputs()
        inp["record"] = None
        self.assertIn("--backend secondary", check(run(inp, cfg), "record")["fix"])

    def test_fixes_name_no_file_system_without_a_registry_name(self):
        # #245: a deployment without file_systems keeps today's commands
        inp = ready_inputs()
        inp["record"]["ladderDrift"] = {"since": iso(dt.timedelta(hours=2)), "problems": ["hourly: gone"]}
        inp["backupTests"] = {"app01_data": backup_test(31)}
        res = run(inp)
        self.assertTrue(check(res, "ladder")["fix"].startswith("scripts/onboard.sh --instance-id"))
        self.assertNotIn("--backend", check(res, "ladder")["fix"] + check(res, "backup")["fix"])

    def test_over_cap_ladder_drift_says_to_shorten_on_ontap_before_onboarding(self):
        # #222: onboard.sh alone is refused while a policy copy is over lock_max_hours
        inp = ready_inputs()
        inp["record"]["ladderDrift"] = {"since": iso(dt.timedelta(hours=2)),
                                        "problems": ["daily: retention 400 h, longer than lock_max_hours 168"]}
        c = check(run(inp), "ladder")
        self.assertIn("Shorten", c["text"])
        self.assertIn("on ONTAP first", c["text"])

    def test_ladder_older_than_the_stale_limit_warns(self):
        inp = ready_inputs()
        inp["snapshots"]["app01_data"] = [locked_snap("drsfsxn_ladder.2", dt.timedelta(hours=3))]
        res = run(inp)
        self.assertEqual(check(res, "ladder")["status"], "warn")
        self.assertIn("app01_data", check(res, "ladder")["text"])
        self.assertEqual(res["state"], "warn")
        self.assertEqual(check(run(inp, {**CFG, "ladderStaleHours": 4}), "ladder")["status"], "pass")

    def test_a_volume_without_a_running_lock_is_critical(self):
        inp = ready_inputs()
        inp["snapshots"]["app01_data"] = [locked_snap("drsfsxn_ladder.1", dt.timedelta(minutes=5), lock=-dt.timedelta(hours=1)),
                                          locked_snap("hourly.1", dt.timedelta(minutes=5), lock=None)]
        res = run(inp)
        c = check(res, "ladder")
        self.assertEqual(c["status"], "crit")
        self.assertIn("app01_data", c["text"])
        self.assertIn("onboard.sh", c["fix"])
        self.assertEqual(res["state"], "drift")

    def test_multi_volume_host_not_on_latest_is_critical_with_the_one_volume_fix(self):  # #196, records from before
        inp = ready_inputs()
        inp["volumes"] = ["app01_data", "app01_log"]
        inp["snapshots"]["app01_log"] = [locked_snap("drsfsxn_ladder.1", dt.timedelta(minutes=5))]
        c = check(run(inp), "ladder")
        self.assertEqual(c["status"], "crit")
        self.assertIn("span volumes app01_data, app01_log", c["text"])
        self.assertIn("#196", c["text"])
        self.assertIn('"snapshotSelection":"latest"', c["fix"])
        self.assertNotIn("onboard.sh", c["fix"])

    def test_ladder_unread_volume_is_unknown_not_crit(self):
        inp = ready_inputs()
        inp["snapshots"] = {"app01_data": None}
        self.assertEqual(check(run(inp), "ladder")["status"], "unknown")
        inp["snapshots"] = None
        self.assertEqual(check(run(inp), "ladder")["status"], "unknown")

    def test_ladder_and_verified_are_na_with_selection_latest(self):
        inp = ready_inputs()
        inp["record"]["snapshotSelection"] = "latest"
        inp["snapshots"] = {"app01_data": []}
        inp["record"].pop("lastVerifiedGood")
        res = run(inp)
        self.assertEqual((check(res, "ladder")["status"], check(res, "verified")["status"]), ("na", "na"))
        self.assertEqual(res["state"], "ready")

    def test_no_mapped_lun_makes_the_ladder_na(self):
        inp = ready_inputs()
        inp["volumes"], inp["snapshots"] = [], {}
        self.assertEqual(check(run(inp), "ladder")["status"], "na")

    # ---- verified
    def test_verified_passes_with_more_than_the_warn_window_left(self):
        c = check(run(), "verified")
        self.assertEqual(c["status"], "pass")
        self.assertIn("drsfsxn_ladder.1", c["text"])

    def test_verified_lock_running_out_warns(self):
        inp = ready_inputs()
        inp["record"]["lastVerifiedGood"]["lockUntil"] = iso(-dt.timedelta(hours=24))
        self.assertEqual(check(run(inp), "verified")["status"], "warn")
        self.assertEqual(check(run(inp, {**CFG, "verifiedWarnHours": 1}), "verified")["status"], "pass")

    def test_verified_lock_expired_is_critical(self):
        inp = ready_inputs()
        inp["record"]["lastVerifiedGood"]["lockUntil"] = iso(dt.timedelta(hours=1))
        res = run(inp)
        self.assertEqual(check(res, "verified")["status"], "crit")
        self.assertIn("drs-test.sh drill", check(res, "verified")["fix"])
        self.assertEqual(res["state"], "drift")

    def test_verified_unreadable_lock_time_is_critical(self):
        inp = ready_inputs()
        inp["record"]["lastVerifiedGood"]["lockUntil"] = "soon"
        self.assertEqual(check(run(inp), "verified")["status"], "crit")

    def test_no_verified_restore_point_yet_is_untested(self):
        inp = ready_inputs()
        inp["record"].pop("lastVerifiedGood")
        res = run(inp)
        self.assertEqual(check(res, "verified")["status"], "untested")
        self.assertEqual(res["state"], "untested")

    # ---- backup
    def test_backup_is_na_without_a_recorded_restore_test(self):
        inp = ready_inputs()
        inp["backupTests"] = {}
        res = run(inp)
        self.assertEqual(check(res, "backup")["status"], "na")
        self.assertEqual(res["state"], "ready")

    def test_backup_recent_pass(self):
        inp = ready_inputs()
        inp["backupTests"] = {"app01_data": backup_test(2)}
        self.assertEqual(check(run(inp), "backup")["status"], "pass")

    def test_backup_failed_or_old_or_partial_warns(self):
        cases = {"failed": {"app01_data": backup_test(1, "fail", "LUN sizes differ")},
                 "old": {"app01_data": backup_test(31)},
                 "bad record": {"app01_data": "not a record"}}
        for name, tests in cases.items():
            inp = ready_inputs()
            inp["backupTests"] = tests
            c = check(run(inp), "backup")
            self.assertEqual(c["status"], "warn", name)
            self.assertIn("backup-restore-test.sh", c["fix"], name)
        self.assertIn("LUN sizes differ", check(run({**ready_inputs(), "backupTests": cases["failed"]}), "backup")["text"])
        inp = ready_inputs()
        inp["volumes"] = ["app01_data", "app01_log"]
        inp["snapshots"]["app01_log"] = inp["snapshots"]["app01_data"]
        inp["backupTests"] = {"app01_data": backup_test(1)}
        c = check(run(inp), "backup")
        self.assertEqual(c["status"], "warn")
        self.assertIn("app01_log", c["text"])

    def test_backup_unreadable_is_unknown(self):
        inp = ready_inputs()
        inp["backupTests"] = None
        self.assertEqual(check(run(inp), "backup")["status"], "unknown")

    # ---- anomaly
    def test_anomaly_on_the_record_is_critical(self):
        inp = ready_inputs()
        inp["record"]["anomaly"] = {"since": iso(dt.timedelta(hours=2)), "reason": "snapshot growth 8x"}
        res = run(inp)
        c = check(res, "anomaly")
        self.assertEqual(c["status"], "crit")
        self.assertIn("snapshot growth 8x", c["text"])
        self.assertEqual(res["state"], "drift")
        self.assertEqual(check(run(), "anomaly")["status"], "pass")

    def test_anomaly_text_names_the_volume_signal_and_rate_ladder_check_records(self):
        inp = ready_inputs()
        inp["record"]["anomaly"] = {"since": "2025-01-10T10:00:00Z", "volume": "app01_data",
                                    "signal": "snapshot-growth", "pct": 34.5}
        c = check(run(inp), "anomaly")
        self.assertEqual(c["status"], "crit")
        for part in ("2025-01-10T10:00:00Z", "app01_data", "snapshot-growth", "34.5 %/h"):
            self.assertIn(part, c["text"])
        self.assertIn("clear_anomaly", c["fix"])

    # ---- shared
    def test_new_checks_wait_for_onboarding_to_finish(self):
        inp = ready_inputs()
        inp["progress"] = progress(status="running", step=4)
        res = run(inp)
        for cid in ("ladder", "verified", "backup", "anomaly"):
            self.assertEqual(check(res, cid)["status"], "pending", cid)

    def test_failed_over_host_verified_is_na_the_rest_still_apply(self):
        """No drill can run while failed over, so an expired verified lock has no fix: n/a, not crit (review of #194)."""
        inp = ready_inputs()
        inp["drState"] = "recovered"
        inp["record"]["lastVerifiedGood"]["lockUntil"] = iso(dt.timedelta(hours=1))
        inp["record"]["anomaly"] = {"since": iso(dt.timedelta(hours=2)), "reason": "x"}
        res = run(inp)
        self.assertEqual(check(res, "verified")["status"], "na")
        self.assertEqual((check(res, "ladder")["status"], check(res, "anomaly")["status"]), ("pass", "crit"))

    def test_no_host_record_makes_them_na(self):
        inp = ready_inputs()
        inp["record"] = None
        res = run(inp)
        for cid in ("ladder", "verified", "anomaly"):
            self.assertEqual(check(res, cid)["status"], "na", cid)


if __name__ == "__main__":
    unittest.main()
