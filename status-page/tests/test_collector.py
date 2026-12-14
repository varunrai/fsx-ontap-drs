"""Unit tests for the live collector (stdlib unittest; no AWS access).

Run: python3 -m unittest discover -s status-page/tests -t status-page
"""

import datetime as dt
import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import collector  # noqa: E402

NOW = dt.datetime(2025, 1, 10, 12, 0, tzinfo=dt.timezone.utc)
SRC, DRILL, REC = "i-0aaaaaaaaaaaaaaaa", "i-0dddddddddddddddd", "i-01111111111111111"
LIF_A, LIF_B = "10.20.1.45", "10.20.2.87"
CFG = {"region": "ap-southeast-1", "fsxId": "fs-0eeeeeeeeeeeeeeee", "svm": "svm1", "function": "orch",
       "paramPrefix": "/drs-fsxn", "automationDoc": "drs-fsxn-attach",
       "securityGroups": {"isolated": ["sg-iso"], "drill": ["sg-drill"], "prod": ["sg-prod"]},
       "drSubnetId": "subnet-0bbbbbbbbbbbbbbbb", "recoveryProfile": "drs-fsxn-recovery",
       "postLaunchDoc": "drs-fsxn-PostLaunchTrigger", "drillMaxAgeDays": 30, "progressStaleHours": 2}
READY_SETTINGS = {  # launch settings of a correctly onboarded host (readiness: all pass)
    "launchConfig": {"postLaunchEnabled": True, "copyPrivateIp": False, "launchDisposition": "STARTED",
                     "targetInstanceTypeRightSizingMethod": "NONE", "ec2LaunchTemplateID": "lt-0123456789abcdef0"},
    "launchActions": [{"name": "FSxN attach LUNs", "active": True, "optional": False,
                       "actionCode": "drs-fsxn-PostLaunchTrigger"}],
    "replicationConfig": {"autoReplicateNewDisks": False},
    "launchTemplate": {"NetworkInterfaces": [{"DeviceIndex": 0, "SubnetId": "subnet-0bbbbbbbbbbbbbbbb", "Groups": ["sg-iso"]}],
                       "IamInstanceProfile": {"Name": "drs-fsxn-recovery"}, "MetadataOptions": {"HttpTokens": "required"}}}


def session(iqn, src_ip, lif_ip, igroup):
    return {"initiator": {"name": iqn}, "igroups": [{"name": igroup}],
            "connections": [{"initiator_address": {"address": src_ip}, "interface": {"ip": {"address": lif_ip}}}]}


def ec2(iid, az, state, ip, sgs, name="APP01"):
    return {"InstanceId": iid, "State": {"Name": state}, "Placement": {"AvailabilityZone": az},
            "NetworkInterfaces": [{"PrivateIpAddress": ip}],
            # DRS copies the source's tags (copyTags) to drill/recovery instances, so all carry drs-fsxn:host
            "Tags": [{"Key": "Name", "Value": name}, {"Key": "drs-fsxn:host", "Value": "APP01"}],
            "SecurityGroups": [{"GroupId": g, "GroupName": g} for g in sgs]}


def automation(iid, status, steps):
    return {"AutomationExecutionId": f"11111111-2222-3333-4444-{iid[2:14]}", "AutomationExecutionStatus": status,
            "ExecutionStartTime": "2025-01-10T19:50:00+08:00", "Parameters": {"InstanceId": [iid]},
            "StepExecutions": [{"StepName": n, "StepStatus": s} for n, s in steps]}


def base_raw():
    expires = int(NOW.timestamp()) + 3600
    return {
        "errors": [],
        "hostParams": [{"Name": "/drs-fsxn/host/APP01", "Value": json.dumps(
            {"hostname": "APP01", "iqn": "iqn.1991-05.com.microsoft:app01", "instanceId": SRC,
             "consistencyGroup": "cg_app01", "sessionsPerTarget": 2, "volumes": {"DATA": "D"},
             "lastVerifiedGood": {"snapshot": "drsfsxn_ladder.1", "createTime": "2025-01-10T11:00:00Z",
                                  "verifiedAt": "2025-01-10T11:45:00Z", "lockUntil": "2025-01-17T11:45:00Z"}})}],
        "snapshots": {"app01_data": [{"name": "drsfsxn_ladder.2", "create_time": "2025-01-10T11:50:00Z",
                                      "snaplock_expiry_time": "2025-01-11T11:50:00Z"}]},
        "backupParams": [{"Name": "/drs-fsxn/backup/app01_data", "Value": json.dumps(
            {"recoveryPoint": "rp-1", "restoredAt": "2025-01-09T12:00:00Z", "seconds": 900, "result": "pass"})}],
        "sourceServers": [{"sourceServerID": "s-0bbbbbbbbbbbbbbbb", "replicationDirection": "FAILOVER",
                           "sourceProperties": {"identificationHints": {"awsInstanceID": SRC, "hostname": "app01.corp"}},
                           "dataReplicationInfo": {"dataReplicationState": "CONTINUOUS", "lagDuration": "PT4S",
                                                   "lastSnapshotDateTime": "2025-01-10T11:50:00Z",
                                                   "replicatedDisks": [{"deviceName": "\\\\?\\PhysicalDrive0"}]}}],
        "recoveryInstances": [{"recoveryInstanceID": "ri-1", "ec2InstanceID": DRILL, "isDrill": True, "sourceServerID": "s-0bbbbbbbbbbbbbbbb"}],
        "jobs": [{"jobID": "drsjob-0cccccccccccccccc", "type": "LAUNCH", "initiatedBy": "START_DRILL", "status": "COMPLETED",
                  "creationDateTime": "2025-01-10T11:40:00Z",
                  "participatingServers": [{"sourceServerID": "s-0bbbbbbbbbbbbbbbb", "launchStatus": "LAUNCHED"}]}],
        "fileSystem": {"FileSystemId": "fs-0eeeeeeeeeeeeeeee", "StorageCapacity": 1024, "Lifecycle": "AVAILABLE",
                       "SubnetIds": ["subnet-0aaaaaaaaaaaaaaaa", "subnet-0bbbbbbbbbbbbbbbb"], "Tags": [{"Key": "Name", "Value": "lab"}],
                       "OntapConfiguration": {"PreferredSubnetId": "subnet-0aaaaaaaaaaaaaaaa", "DeploymentType": "MULTI_AZ_1",
                                              "ThroughputCapacity": 128}},
        "subnets": [{"SubnetId": "subnet-0aaaaaaaaaaaaaaaa", "AvailabilityZone": "ap-southeast-1a"},
                    {"SubnetId": "subnet-0bbbbbbbbbbbbbbbb", "AvailabilityZone": "ap-southeast-1b"}],
        "metrics": {"throughput": [10.0, 12.5], "iops": [100, 120], "latency": [0.4, 0.5], "used": [200 * 1024 ** 3]},
        "lifs": [{"name": "iscsi_1", "ip": {"address": LIF_A}, "state": "up",
                  "location": {"home_node": {"name": "FsxId1-01"}, "node": {"name": "FsxId1-01"}}},
                 {"name": "iscsi_2", "ip": {"address": LIF_B}, "state": "up",
                  "location": {"home_node": {"name": "FsxId1-02"}, "node": {"name": "FsxId1-02"}}}],
        "sessions": [session("iqn.1991-05.com.microsoft:app01", "10.20.1.21", lif, "app01")
                     for lif in (LIF_A, LIF_A, LIF_B, LIF_B)]
        + [session(f"iqn.1991-05.com.microsoft:drill-{DRILL[2:]}", "10.20.2.31", lif, f"drl_{DRILL[2:]}")
           for lif in (LIF_A, LIF_A, LIF_B)],  # one drill path missing
        "volumes": [
            {"name": "app01_data", "uuid": "vu-data", "space": {"size": 100 * 1024 ** 3, "used": 40 * 1024 ** 3}, "clone": {"is_flexclone": False},
             "metric": {"iops": {"total": 900}, "latency": {"total": 450}, "throughput": {"total": 10485760}}},
            {"name": f"drl_{DRILL[2:]}_app01_data", "uuid": "vu-clone", "space": {"size": 100 * 1024 ** 3, "used": 1024 ** 3},
             "clone": {"is_flexclone": True, "parent_volume": {"name": "app01_data"}},
             "comment": f"drs-fsxn-drill instance={DRILL} job=drsjob-0cccccccccccccccc host=APP01 expires={expires}",
             "qos": {"policy": {"name": "drill-qos"}}},
        ],
        "igroups": [{"name": "app01", "initiators": [{"name": "iqn.1991-05.com.microsoft:app01"}]},
                    {"name": f"drl_{DRILL[2:]}", "initiators": [{"name": f"iqn.1991-05.com.microsoft:drill-{DRILL[2:]}"}]}],
        "lunMaps": [{"lun": {"name": "/vol/app01_data/lun0"}, "igroup": {"name": "app01"}},
                    {"lun": {"name": f"/vol/drl_{DRILL[2:]}_app01_data/lun0"}, "igroup": {"name": f"drl_{DRILL[2:]}"}}],
        "luns": [{"name": "/vol/app01_data/lun0", "serial_number": "lWB1g+a18zBB",
                  "space": {"size": 50 * 1024 ** 3, "used": 5 * 1024 ** 3}},
                 {"name": f"/vol/drl_{DRILL[2:]}_app01_data/lun0", "serial_number": "lWB1g+clone1",
                  "space": {"size": 50 * 1024 ** 3, "used": 1024 ** 3}}],
        "diskReports": [
            {"Name": f"/drs-fsxn/disks/{SRC}", "Value": json.dumps({"t": "2025-01-10T11:00:00Z", "d": [
                {"s": "lWB1g+a18zBB", "n": 1, "b": 50 * 1024 ** 3,
                 "p": [{"l": "D", "lb": "DATA", "b": 49 * 1024 ** 3, "f": 9 * 1024 ** 3}]}]})},
            {"Name": f"/drs-fsxn/disks/{DRILL}", "Value": json.dumps({"t": "2025-01-10T11:30:00Z", "d": [
                {"s": "lWB1g+clone1", "n": 1, "b": 50 * 1024 ** 3,
                 "p": [{"l": "D", "lb": "DATA", "b": 49 * 1024 ** 3, "f": 8 * 1024 ** 3}]}]})}],
        "readiness": {"bySource": {"s-0bbbbbbbbbbbbbbbb": json.loads(json.dumps(READY_SETTINGS))}, "errors": []},
        "onboardingParams": [],
        "instances": [ec2(SRC, "ap-southeast-1a", "running", "10.20.1.21", ["sg-prod"]),
                      ec2(DRILL, "ap-southeast-1b", "running", "10.20.2.31", ["sg-iso", "sg-drill"], "APP01-drill")],
        "ebs": [{"VolumeId": "vol-0ffffffffffffffff", "Size": 80, "VolumeType": "gp3", "Attachments": [{"InstanceId": SRC, "Device": "/dev/sda1"}]}],
        "automations": [automation(DRILL, "Success", [(n, "Success") for n in collector.WORKFLOW_STEPS]
                                   + [("NotifyFailure", "Pending"), ("FailExecution", "Pending")])],
    }


class BuildStatusTest(unittest.TestCase):
    def test_drill_topology(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        host = st["hosts"][0]
        self.assertEqual(host["state"], "drill")
        src = next(i for i in host["instances"] if i["role"] == "source")
        drill = next(i for i in host["instances"] if i["role"] == "drill")
        self.assertTrue(src["production"])
        self.assertEqual([(p["lif"], p["sessions"], p["state"]) for p in src["paths"]],
                         [(LIF_A, 2, "up"), (LIF_B, 2, "up")])
        self.assertEqual(drill["network"], "drill")
        self.assertEqual(drill["iqn"], f"iqn.1991-05.com.microsoft:drill-{DRILL[2:]}")
        self.assertEqual([l["kind"] for l in drill["luns"]], ["clone"])
        self.assertEqual(drill["workflow"]["status"], "Success")
        self.assertNotIn("FailClosed", [s["name"] for s in drill["workflow"]["steps"]])
        self.assertEqual(src["ebs"][0]["sizeGiB"], 80)
        self.assertEqual((host["volumes"], host["driveLetters"]), (["app01_data"], {"DATA": "D"}))
        # 3 of 4 drill sessions -> MPIO warning on the drill instance only
        self.assertEqual(host["health"], "warn")
        self.assertEqual([a["text"] for a in host["alerts"]], [f"{DRILL}: MPIO 3/4 paths"])

    def test_fsxn_and_volumes(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        f = st["fsxn"]
        self.assertEqual(f["azs"], ["ap-southeast-1a", "ap-southeast-1b"])
        self.assertEqual([l["az"] for l in f["lifs"]], ["ap-southeast-1a", "ap-southeast-1b"])
        self.assertEqual([(n["state"], n["takeover"]) for n in f["nodes"]], [("up", None), ("up", None)])

        self.assertEqual(f["capacity"], {"totalGiB": 1024, "usedGiB": 200.0, "poolUsedGiB": None})
        clone = next(v for v in st["volumes"] if v["kind"] == "clone")
        self.assertEqual((clone["parent"], clone["owner"], clone["host"], clone["qos"]),
                         ("app01_data", DRILL, "APP01", "drill-qos"))
        self.assertGreater(clone["expiresAt"], NOW.isoformat())
        prod = next(v for v in st["volumes"] if v["name"] == "app01_data")
        self.assertEqual((prod["latencyMs"], prod["throughputMBps"]), (0.45, 10.0))

    def test_node_state_from_lifs(self):
        raw = base_raw()
        # node 02 down: observed on a real failover (#130), its LIF goes down on its home node and does not move
        raw["lifs"][1]["state"] = "down"
        f = collector.build_status(raw, CFG, NOW)["fsxn"]
        self.assertEqual([(n["name"][-2:], n["state"], n["takeover"]) for n in f["nodes"]],
                         [("01", "up", None), ("02", "down", None)])

    def test_purged_drill_instance_is_not_listed(self):
        """#71: DRS keeps a recovery-instance record after EC2 purged the drill instance."""
        raw = base_raw()
        raw["instances"] = [i for i in raw["instances"] if i["InstanceId"] != DRILL]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertNotIn(DRILL, [i["instanceId"] for i in host["instances"]])
        self.assertTrue(any(i["role"] == "source" for i in host["instances"]))

    def test_recovered_and_fenced(self):
        raw = base_raw()
        raw["hostParams"][0]["Value"] = json.dumps({"hostname": "APP01", "instanceId": REC,
                                                    "iqn": f"iqn.1991-05.com.microsoft:app01-{REC[2:]}"})
        raw["recoveryInstances"] = [{"ec2InstanceID": REC, "isDrill": False, "sourceServerID": "s-0bbbbbbbbbbbbbbbb"}]
        raw["instances"] = [ec2(SRC, "ap-southeast-1a", "stopped", "10.20.1.21", ["sg-prod"]),
                            ec2(REC, "ap-southeast-1b", "running", "10.20.2.41", ["sg-prod"])]
        raw["sessions"] = []
        raw["automations"] = [automation(REC, "InProgress", [("WaitForSsmOnline", "Success"), ("Prepare", "InProgress")])]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertEqual(host["state"], "recovered")
        src = next(i for i in host["instances"] if i["instanceId"] == SRC)
        rec = next(i for i in host["instances"] if i["instanceId"] == REC)
        self.assertTrue(src["fenced"])
        self.assertTrue(rec["production"])
        # T-20: old source still running (partition healed) but its IQN maps no LUNs -> fenced + warning
        rotated = json.loads(json.dumps(raw))
        rotated["instances"][0] = ec2(SRC, "ap-southeast-1a", "running", "10.20.1.21", ["sg-prod"])
        rotated["sessions"] = [session("iqn.1991-05.com.microsoft:app01", "10.20.1.21", LIF_A, "ig_x")]
        rotated["igroups"][0]["initiators"] = [{"name": f"iqn.1991-05.com.microsoft:app01-{REC[2:]}"}]
        h2 = collector.build_status(rotated, CFG, NOW)["hosts"][0]
        s2 = next(i for i in h2["instances"] if i["instanceId"] == SRC)
        self.assertTrue(s2["fenced"])
        self.assertIn("fenced by IQN rotation", " ".join(a["text"] for a in h2["alerts"]))
        self.assertEqual([s["status"] for s in rec["workflow"]["steps"][:3]], ["Success", "InProgress", "Pending"])
        # IQN rotated in the prod igroup, no sessions yet: expected while the pipeline runs ...
        raw["igroups"][0]["initiators"] = [{"name": f"iqn.1991-05.com.microsoft:app01-{REC[2:]}"}]
        self.assertEqual(collector.build_status(raw, CFG, NOW)["hosts"][0]["health"], "ok")
        # ... but critical once it has finished
        raw["automations"] = [automation(REC, "Success", [(n, "Success") for n in collector.WORKFLOW_STEPS])]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertEqual(host["health"], "crit")
        # sessionsPerTarget defaults to 2 (orchestrator default) -> 4 expected paths
        self.assertIn(f"{REC}: MPIO 0/4 paths", [a["text"] for a in host["alerts"]])

    def test_failed_workflow_and_expired_clone(self):
        raw = base_raw()
        raw["volumes"][1]["comment"] = raw["volumes"][1]["comment"].rsplit("expires=", 1)[0] + "expires=1"
        raw["automations"] = [automation(DRILL, "Failed", [("VerifySessions", "Failed"), ("NotifyFailure", "Success")])]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        texts = [a["text"] for a in host["alerts"]]
        self.assertIn(f"{DRILL}: post-launch failed (fail-closed)", texts)
        self.assertIn("1 drill clone(s) past TTL", texts)
        self.assertEqual(host["health"], "crit")
        drill = next(i for i in host["instances"] if i["role"] == "drill")
        self.assertEqual(drill["workflow"]["steps"][-1], {"name": "FailClosed", "status": "Failed"})

    def test_rejected_run_against_production_is_an_event_not_an_alert(self):
        raw = base_raw()
        raw["automations"].insert(0, automation(SRC, "Failed", [("Prepare", "Failed"), ("NotifyFailure", "Success")]))
        st = collector.build_status(raw, CFG, NOW)
        host = st["hosts"][0]
        src = next(i for i in host["instances"] if i["role"] == "source")
        self.assertIsNone(src["workflow"])
        self.assertNotIn("post-launch failed", " ".join(a["text"] for a in host["alerts"]))
        ev = next(e for e in st["events"] if SRC in e["text"])
        self.assertEqual(ev["level"], "warn")
        self.assertIn("production untouched", ev["text"])

    def test_partial_data_does_not_crash(self):
        raw = {"errors": ["sessions: boom"], "hostParams": base_raw()["hostParams"]}
        st = collector.build_status(raw, CFG, NOW)
        self.assertEqual(st["errors"], ["sessions: boom"])
        self.assertEqual(st["hosts"][0]["state"], "unknown")  # #286: no DRS read is not "unprotected"

    # #286: a failed read never shows a host as healthy or as a confident DR state
    def _without(self, *keys):
        raw = base_raw()
        for k in keys:
            raw[k] = None
        return collector.build_status(raw, CFG, NOW)["hosts"][0]

    def test_ontap_unread_is_not_healthy_and_ready(self):
        raw = base_raw()
        for k in ("sessions", "igroups", "lunMaps", "luns", "volumes", "lifs"):
            raw.pop(k)  # a failed ONTAP batch leaves its keys out
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertNotEqual(host["health"], "ok")
        self.assertIn("could not read ONTAP", " ".join(a["text"] for a in host["alerts"]))
        checks = {c["id"]: c["status"] for c in host["readiness"]["checks"]}
        self.assertEqual((checks["ladder"], checks["backup"]), ("unknown", "unknown"))
        self.assertNotEqual(host["readiness"]["state"], "ready")

    def test_source_servers_unread_is_unknown_not_unprotected(self):
        host = self._without("sourceServers")
        self.assertEqual(host["state"], "unknown")
        self.assertNotEqual(host["health"], "ok")
        self.assertIn("DRS source servers", " ".join(a["text"] for a in host["alerts"]))

    def test_recovery_instances_unread_is_unknown_not_protected(self):
        host = self._without("recoveryInstances")
        self.assertEqual(host["state"], "unknown")
        self.assertEqual({c["id"]: c["status"] for c in host["readiness"]["checks"]}["lastDrill"], "unknown")
        self.assertNotEqual(host["readiness"]["state"], "ready")

    def test_instances_unread_is_not_healthy(self):
        host = self._without("instances")
        self.assertNotEqual(host["health"], "ok")
        self.assertIn("EC2 instances", " ".join(a["text"] for a in host["alerts"]))

    def test_host_records_unread_is_not_a_missing_record(self):
        raw = base_raw()
        raw["hostParams"] = None
        raw["onboardingParams"] = [{"Name": "/drs-fsxn/onboarding/APP01", "Value": json.dumps(
            {"v": 1, "host": "APP01", "instanceId": SRC, "status": "done", "step": 4})}]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        record = next(c for c in host["readiness"]["checks"] if c["id"] == "record")
        self.assertEqual(record["status"], "unknown")
        self.assertFalse([a for a in host["alerts"] if a["level"] == "crit" and "record" in a["text"]])

    def test_all_reads_ok_adds_no_unread_alert(self):
        host = collector.build_status(base_raw(), CFG, NOW)["hosts"][0]
        self.assertFalse([a for a in host["alerts"] if a["kind"] == "unread"])

    def test_events_sorted_utc(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        times = [e["time"] for e in st["events"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(t.endswith("+00:00") for t in times))


    def test_drive_letters_from_guest_reports(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        host = st["hosts"][0]
        src = next(i for i in host["instances"] if i["role"] == "source")
        drill = next(i for i in host["instances"] if i["role"] == "drill")
        lun = src["luns"][0]
        self.assertEqual((lun["letter"], lun["label"], lun["sizeGiB"], lun["usedGiB"], lun["fsSizeGiB"], lun["fsUsedGiB"]),
                         ("D", "DATA", 50.0, 5.0, 49.0, 40.0))
        self.assertEqual((drill["luns"][0]["letter"], drill["luns"][0]["fsUsedGiB"]), ("D", 41.0))
        self.assertEqual(src["diskReportAt"], "2025-01-10T11:00:00+00:00")
        vol = next(v for v in st["volumes"] if v["name"] == "app01_data")
        self.assertEqual([(l["name"], l["letter"], l["igroups"]) for l in vol["luns"]], [("lun0", "D", ["app01"])])

    def test_no_report_means_no_letter(self):
        raw = base_raw()
        raw["diskReports"] = None
        src = next(i for i in collector.build_status(raw, CFG, NOW)["hosts"][0]["instances"] if i["role"] == "source")
        self.assertNotIn("letter", src["luns"][0])
        self.assertEqual(src["luns"][0]["sizeGiB"], 50.0)

    def test_a_malformed_report_is_skipped_and_named(self):  # #287: any guest can write any report
        for bad in ({"d": [1]}, {"d": 5}, "b", {"t": 1e20, "d": []}, {"t": {"x": 1}, "d": []},
                    {"d": [{"s": "x", "p": [{"l": "E", "b": "big"}]}]}, {"d": [{"s": 7, "p": []}]},
                    {"d": [{"s": "x", "p": "nope"}]}, {"d": [{"s": "x", "p": [{"l": 5}]}]}):
            raw = base_raw()
            raw["diskReports"].append({"Name": "/drs-fsxn/disks/i-0ffffffffffffffff", "Value": json.dumps(bad)})
            st = collector.build_status(raw, CFG, NOW)
            self.assertEqual(len(st["hosts"]), 1, bad)
            src = next(i for i in st["hosts"][0]["instances"] if i["role"] == "source")
            self.assertEqual(src["luns"][0]["letter"], "D", bad)  # the good reports still apply
            if bad != "b":  # a JSON string is no report at all (no disks), as before
                self.assertTrue(any("disk report i-0ffffffffffffffff: unreadable" in e for e in st["errors"]), bad)

    def test_parse_disk_report_reads_a_good_report(self):
        t, by_serial = collector.parse_disk_report(json.dumps({"t": 1736506800, "d": [
            {"s": "S1", "n": 2, "p": [{"l": "E", "lb": "LOGS", "b": 2 * 1024 ** 3, "f": 1024 ** 3}]}]}))
        self.assertEqual(t, "2025-01-10T11:00:00+00:00")
        self.assertEqual(by_serial["S1"], {"letter": "E", "label": "LOGS", "diskNumber": 2, "fsSizeGiB": 2.0,
                                           "fsUsedGiB": 1.0})


class AlertTagsTest(unittest.TestCase):
    def test_alert_kinds_refs_targets(self):
        raw = base_raw()
        raw["volumes"][1]["comment"] = raw["volumes"][1]["comment"].rsplit("expires=", 1)[0] + "expires=1"
        raw["automations"] = [automation(DRILL, "Failed", [("VerifySessions", "Failed"), ("NotifyFailure", "Success")])]
        st = collector.build_status(raw, CFG, NOW)
        host = st["hosts"][0]
        drill = next(i for i in host["instances"] if i["role"] == "drill")
        post = next(a for a in host["alerts"] if a["kind"] == "postlaunch")
        self.assertEqual((post["ref"], post["target"]), (DRILL, {"view": "status", "focus": "instance"}))
        self.assertEqual(post["since"], drill["workflow"]["started"])
        clone = next(v for v in st["volumes"] if v["kind"] == "clone")
        clones = next(a for a in host["alerts"] if a["kind"] == "clones")
        self.assertIsNone(clones["ref"])
        self.assertEqual(clones["target"], {"view": "status", "focus": "clones"})
        self.assertEqual(clones["since"], clone["expiresAt"])

    def test_several_clones_since_is_the_earliest_expiry(self):
        """#137: with several clones past their TTL the alert started when the first of them expired, whatever their order."""
        raw = base_raw()
        clone = raw["volumes"][1]
        stem = clone["comment"].rsplit("expires=", 1)[0]
        now_s = int(NOW.timestamp())
        later, earliest, future = now_s - 600, now_s - 7200, now_s + 3600
        clone["comment"] = stem + f"expires={later}"
        for suffix, exp in (("logs", earliest), ("tmp", future)):
            raw["volumes"].append(dict(json.loads(json.dumps(clone)), name=f"drl_{DRILL[2:]}_app01_{suffix}", comment=stem + f"expires={exp}"))
        st = collector.build_status(raw, CFG, NOW)
        self.assertEqual(sum(1 for v in st["volumes"] if v["kind"] == "clone"), 3)  # the test is looking at three clones
        clones = next(a for a in st["hosts"][0]["alerts"] if a["kind"] == "clones")
        self.assertEqual(clones["text"], "2 drill clone(s) past TTL")
        self.assertEqual(clones["since"], collector._iso(earliest))

    def test_mpio_alert_has_ref_and_no_since(self):
        host = collector.build_status(base_raw(), CFG, NOW)["hosts"][0]
        a = next(a for a in host["alerts"] if a["kind"] == "mpio")
        self.assertEqual((a["kind"], a["ref"]), ("mpio", DRILL))
        self.assertEqual(a["target"], {"view": "status", "focus": "instance"})
        self.assertNotIn("since", a)

    def test_lag_since_is_now_minus_lag(self):
        raw = base_raw()
        raw["sourceServers"][0]["dataReplicationInfo"]["lagDuration"] = "PT400S"
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        a = next(a for a in host["alerts"] if a["kind"] == "lag")
        self.assertIsNone(a["ref"])
        self.assertEqual(a["target"], {"view": "status", "focus": "replication"})
        # rounded down to the minute, so the bell's markup does not change on every poll
        self.assertEqual(a["since"], collector._iso((NOW - dt.timedelta(seconds=400)).replace(second=0, microsecond=0).timestamp()))
        self.assertEqual(a["since"], "2025-01-10T11:53:00+00:00")

    def test_lag_since_is_stable_within_a_minute(self):
        sinces = []
        for now, lag in ((NOW.replace(second=20, microsecond=123456), 400), (NOW.replace(second=30, microsecond=654321), 405)):
            raw = base_raw()
            raw["sourceServers"][0]["dataReplicationInfo"]["lagDuration"] = "PT%dS" % lag
            host = collector.build_status(raw, CFG, now)["hosts"][0]
            sinces.append(next(a for a in host["alerts"] if a["kind"] == "lag")["since"])
        self.assertEqual(sinces[0], sinces[1])
        self.assertTrue(sinces[0].endswith(":00+00:00"), sinces[0])

    def test_readiness_alert_targets_the_readiness_tab(self):
        raw = base_raw()
        raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]["launchTemplate"]["NetworkInterfaces"][0]["Groups"] = ["sg-prod"]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        crit = next(c for c in host["readiness"]["checks"] if c["status"] == "crit")
        a = next(a for a in host["alerts"] if a["kind"] == "readiness")
        self.assertEqual(a["ref"], crit["id"])
        self.assertEqual(a["target"], {"view": "readiness", "focus": "check"})
        self.assertNotIn("since", a)

    def test_fenced_alert_has_ref_and_no_since(self):
        raw = base_raw()
        raw["hostParams"][0]["Value"] = json.dumps({"hostname": "APP01", "instanceId": REC,
                                                    "iqn": f"iqn.1991-05.com.microsoft:app01-{REC[2:]}"})
        raw["recoveryInstances"] = [{"ec2InstanceID": REC, "isDrill": False, "sourceServerID": "s-0bbbbbbbbbbbbbbbb"}]
        raw["instances"] = [ec2(SRC, "ap-southeast-1a", "running", "10.20.1.21", ["sg-prod"]),
                            ec2(REC, "ap-southeast-1b", "running", "10.20.2.41", ["sg-prod"])]
        raw["sessions"] = [session("iqn.1991-05.com.microsoft:app01", "10.20.1.21", LIF_A, "ig_x")]
        raw["igroups"][0]["initiators"] = [{"name": f"iqn.1991-05.com.microsoft:app01-{REC[2:]}"}]
        raw["automations"] = [automation(REC, "Success", [(n, "Success") for n in collector.WORKFLOW_STEPS])]
        a = next(a for a in collector.build_status(raw, CFG, NOW)["hosts"][0]["alerts"] if a["kind"] == "fenced")
        self.assertEqual((a["ref"], a["target"]), (SRC, {"view": "status", "focus": "instance"}))
        self.assertNotIn("since", a)

    def test_text_and_level_unchanged(self):
        host = collector.build_status(base_raw(), CFG, NOW)["hosts"][0]
        self.assertEqual((host["alerts"][0]["level"], host["alerts"][0]["text"]), ("warn", f"{DRILL}: MPIO 3/4 paths"))


class HelpersTest(unittest.TestCase):
    def test_iso_duration(self):
        self.assertEqual(collector.iso_duration_seconds("PT4S"), 4)
        self.assertEqual(collector.iso_duration_seconds("P1DT1H2M3.5S"), 90123.5)
        self.assertIsNone(collector.iso_duration_seconds("bogus"))
        self.assertIsNone(collector.iso_duration_seconds("PT"))  # nothing in it is not zero
        for text in ("PT4S", "P1DT1H2M3.5S", "P0D", "bogus", None):  # #328: one parser for both modules
            self.assertEqual(collector.iso_duration_seconds(text), collector.readiness_mod.duration_seconds(text), text)

    def test_iso_time(self):
        self.assertEqual(collector._iso("2026-12-14T08:00:00+08:00"), "2026-12-14T00:00:00+00:00")
        self.assertEqual(collector._iso("2026-12-14T00:00:00Z"), "2026-12-14T00:00:00+00:00")
        self.assertEqual(collector._iso("2026-12-14T00:00:00"), "2026-12-14T00:00:00+00:00")  # no offset: UTC
        self.assertEqual(collector._iso(0), "1970-01-01T00:00:00+00:00")
        self.assertEqual(collector._iso("not a time"), "not a time")  # unreadable text is passed through
        self.assertIsNone(collector._iso(""))

    def test_network_classification(self):
        g = lambda *ids: [{"GroupId": i, "GroupName": i} for i in ids]  # noqa: E731
        sgs = CFG["securityGroups"]
        self.assertEqual(collector._network(g("sg-iso"), sgs), "isolated")
        self.assertEqual(collector._network(g("sg-iso", "sg-drill"), sgs), "drill")
        self.assertEqual(collector._network(g("sg-prod"), sgs), "prod")


class AwsCliTest(unittest.TestCase):
    def test_credentials_resolved_once_and_throttling_retried(self):
        calls = []

        class Res:
            def __init__(self, rc, out="", err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        exp = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)).isoformat()
        script = [Res(0, json.dumps({"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "ST", "Expiration": exp})),
                  Res(255, err="An error occurred (429) when calling the CreateOAuth2Token operation: Rate exceeded."),
                  Res(0, '{"items": []}'), Res(0, '{"items": [1]}')]

        def run(cmd, **kw):
            calls.append((cmd, kw.get("env")))
            return script.pop(0)

        cli = collector.AwsCli("ap-southeast-1", run=run, sleep=lambda s: None)
        self.assertEqual(cli.call("drs", "describe-jobs"), {"items": []})
        self.assertEqual(cli.call("drs", "describe-source-servers"), {"items": [1]})
        self.assertEqual(sum(1 for c, _ in calls if "export-credentials" in c), 1)
        env = calls[-1][1]
        self.assertEqual((env["AWS_ACCESS_KEY_ID"], env["AWS_SESSION_TOKEN"]), ("AK", "ST"))
        self.assertNotIn("AWS_PROFILE", env)

    def test_non_throttling_error_is_not_retried(self):
        class Res:
            returncode, stdout, stderr = 255, "", "AccessDeniedException"

        n = []
        cli = collector.AwsCli("r", run=lambda cmd, **kw: (n.append(1), Res())[1], sleep=lambda s: None)
        cli._env, cli._expires = {}, time.time() + 3600
        with self.assertRaisesRegex(RuntimeError, "AccessDenied"):
            cli.call("drs", "describe-jobs")
        self.assertEqual(len(n), 1)

    def test_aws_processes_are_bounded(self):  # #328: nested pools asked for about 16 at once
        class Res:
            returncode, stdout, stderr = 0, "{}", ""

        lock, running, peak, gate = threading.Lock(), [0], [0], threading.Event()

        def run(cmd, **kw):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            gate.wait(0.2)  # hold the slot a moment so the callers overlap
            with lock:
                running[0] -= 1
            return Res()

        cli = collector.AwsCli("r", run=run, sleep=lambda s: None)
        cli._env, cli._expires = {}, time.time() + 3600
        threads = [threading.Thread(target=cli.call, args=("drs", "describe-jobs")) for _ in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(peak[0], collector.AwsCli.MAX_PROCESSES)


class TtlCacheTest(unittest.TestCase):
    def test_second_get_within_ttl_does_not_reproduce(self):
        now, n = [100.0], []
        cache = collector.TtlCache(lambda: (n.append(1), {"v": len(n)})[1], 15, clock=lambda: now[0])
        self.assertEqual(cache.get(), {"v": 1})
        now[0] += 14
        self.assertEqual(cache.get(), {"v": 1})
        self.assertEqual(len(n), 1)

    def test_expired_ttl_reproduces(self):
        now, n = [100.0], []
        cache = collector.TtlCache(lambda: (n.append(1), {"v": len(n)})[1], 15, clock=lambda: now[0])
        cache.get()
        now[0] += 16
        self.assertEqual(cache.get(), {"v": 2})
        self.assertEqual(len(n), 2)

    def test_concurrent_gets_share_one_production(self):
        n, results = [], []

        def produce():
            n.append(1)
            time.sleep(0.05)
            return {"v": 1}

        cache = collector.TtlCache(produce, 15)
        threads = [threading.Thread(target=lambda: results.append(cache.get())) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(n), 1)
        self.assertEqual(results, [{"v": 1}] * 8)

    def test_exception_not_cached(self):
        calls = []

        def produce():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return {"ok": True}

        cache = collector.TtlCache(produce, 15)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            cache.get()
        self.assertEqual(cache.get(), {"ok": True})


class AwsCliOntapGetTest(unittest.TestCase):
    def test_ontap_get_invokes_function_with_action(self):
        cli = collector.AwsCli("r", function="orch-fn")
        seen = []
        cli.invoke = lambda fn, payload: (seen.append((fn, payload)), [{"records": []}])[1]
        reqs = [{"path": "/x", "params": {"a": 1}}]
        self.assertEqual(cli.ontap_get(reqs), [{"records": []}])
        self.assertEqual(seen, [("orch-fn", {"action": "ontap_get", "requests": reqs})])


class FunctionCliTest(unittest.TestCase):
    """#125 phase 3: a registry backend's ONTAP reads name it; any other backend sends no "backend"."""

    class Parent:
        def __init__(self):
            self.calls = []

        def invoke(self, function, payload):
            self.calls.append((function, payload))
            return []

    def test_function_cli_sends_backend(self):
        parent = self.Parent()
        collector.FunctionCli(parent, "fa", registry="secondary").ontap_get([{"path": "/x", "params": {}}])
        self.assertEqual(parent.calls, [("fa", {"action": "ontap_get", "requests": [{"path": "/x", "params": {}}],
                                                "backend": "secondary"})])

    def test_function_cli_without_registry_sends_none(self):
        parent = self.Parent()
        collector.FunctionCli(parent, "fb").ontap_get([])
        self.assertEqual(parent.calls, [("fb", {"action": "ontap_get", "requests": []})])


class FetchRawTest(unittest.TestCase):
    def test_one_failing_source_is_reported_not_fatal(self):
        class Cli:
            def call(self, service, op, *args):
                if (service, op) == ("drs", "describe-jobs"):
                    raise RuntimeError("AccessDenied")
                return {"Parameters": [], "items": [], "FileSystems": [{}], "MetricDataResults": [],
                        "AutomationExecutionMetadataList": [], "Reservations": [], "Volumes": [], "Subnets": []}

            def ontap_get(self, requests):
                self.requests = requests
                return [{"records": [{"n": i}]} for i in range(len(requests))]

        cli = Cli()
        raw = collector.fetch_raw(cli, CFG, NOW)
        self.assertEqual(len(raw["errors"]), 1)
        self.assertIn("jobs: AccessDenied", raw["errors"][0])
        # one batched GET-only invocation, results split back per ONTAP resource
        self.assertEqual(len(cli.requests), 6)
        self.assertTrue(all(set(r) == {"path", "params"} for r in cli.requests))
        self.assertEqual(raw["lifs"], [{"n": 0}])
        for key in ("sessions", "volumes", "igroups"):
            self.assertIn(key, raw)
        self.assertEqual(raw["luns"], [{"n": 4}])
        self.assertEqual(raw["lunMaps"], [{"n": 5}])


    def test_disks_read_from_disk_prefix(self):
        # #125 phase 2: a backend's host records are under its prefix, disk reports under the deployment's
        cli = RecordingCli()
        collector.fetch_raw(cli, dict(CFG, paramPrefix="/p-b", diskPrefix="/p"), NOW)
        paths = [a[1] for s, op, a in cli.calls if op == "get-parameters-by-path"]
        self.assertIn("/p/disks", paths)
        self.assertIn("/p-b/host", paths)
        self.assertNotIn("/p-b/disks", paths)


class RestorePointReadsTest(unittest.TestCase):
    """#180/#186: snapshots of the host's production volumes and <prefix>/backup records feed four readiness checks."""

    def _cli(self, fail_snapshots=False, fail_backup=False):
        class Cli:
            def __init__(self):
                self.batches, self.paths = [], []

            def call(self, service, op, *args):
                if (service, op) == ("ssm", "get-parameters-by-path"):
                    self.paths.append(args[1])
                    if fail_backup and args[1].endswith("/backup"):
                        raise RuntimeError("AccessDenied")
                return {"Parameters": [], "items": [], "FileSystems": [{}], "MetricDataResults": [],
                        "AutomationExecutionMetadataList": [], "Reservations": [], "Volumes": [], "Subnets": []}

            def ontap_get(self, requests):
                self.batches.append(requests)
                if any("/snapshots" in r["path"] for r in requests):
                    if fail_snapshots:
                        raise RuntimeError("ontap_get: 500")
                    return [{"records": [{"name": "drsfsxn_ladder.2"}]} for _ in requests]
                raw = base_raw()
                return [{"records": raw[k]} for k in ("lifs", "sessions", "volumes", "igroups", "luns", "lunMaps")]
        return Cli()

    def test_fetch_reads_snapshots_of_production_volumes_with_luns_only(self):
        cli = self._cli()
        raw = collector.fetch_raw(cli, CFG, NOW)
        snaps = [b for b in cli.batches if any("/snapshots" in r["path"] for r in b)]
        self.assertEqual(len(snaps), 1)
        self.assertEqual([r["path"] for r in snaps[0]], ["/storage/volumes/vu-data/snapshots"])  # not the drill clone
        self.assertIn("snaplock_expiry_time", snaps[0][0]["params"]["fields"])
        self.assertEqual(raw["snapshots"], {"app01_data": [{"name": "drsfsxn_ladder.2"}]})
        self.assertIn("/drs-fsxn/backup", cli.paths)
        self.assertEqual(raw["errors"], [])

    def test_volume_fields_include_the_uuid(self):
        cli = self._cli()
        collector.fetch_raw(cli, CFG, NOW)
        vols = next(r for r in cli.batches[0] if r["path"] == "/storage/volumes")
        self.assertIn("uuid", vols["params"]["fields"].split(","))

    def test_a_failing_snapshot_read_marks_only_the_ladder_unknown(self):
        raw = collector.fetch_raw(self._cli(fail_snapshots=True), CFG, NOW)
        self.assertIsNone(raw["snapshots"])
        self.assertTrue(any(e.startswith("snapshots:") for e in raw["errors"]), raw["errors"])
        base = {c["id"]: c["status"] for c in collector.build_status(base_raw(), CFG, NOW)["hosts"][0]["readiness"]["checks"]}
        full = base_raw()
        full["snapshots"] = None
        r = collector.build_status(full, CFG, NOW)["hosts"][0]["readiness"]
        by = {c["id"]: c["status"] for c in r["checks"]}
        self.assertEqual((base["ladder"], by["ladder"]), ("pass", "unknown"))
        self.assertEqual({k: v for k, v in by.items() if k != "ladder"}, {k: v for k, v in base.items() if k != "ladder"})
        self.assertEqual(r["state"], "warn")

    def test_a_failing_backup_read_marks_the_backup_check_unknown(self):
        raw = collector.fetch_raw(self._cli(fail_backup=True), CFG, NOW)
        self.assertIsNone(raw["backupParams"])
        full = base_raw()
        full["backupParams"] = None
        r = collector.build_status(full, CFG, NOW)["hosts"][0]["readiness"]
        self.assertEqual(next(c for c in r["checks"] if c["id"] == "backup")["status"], "unknown")

    def test_backup_records_are_matched_to_the_host_volumes(self):
        r = collector.build_status(base_raw(), CFG, NOW)["hosts"][0]["readiness"]
        self.assertEqual(next(c for c in r["checks"] if c["id"] == "backup")["status"], "pass")
        raw = base_raw()
        raw["backupParams"] = [{"Name": "/drs-fsxn/backup/other_data", "Value": raw["backupParams"][0]["Value"]}]
        r = collector.build_status(raw, CFG, NOW)["hosts"][0]["readiness"]
        self.assertEqual(next(c for c in r["checks"] if c["id"] == "backup")["status"], "na")

    def test_a_missing_ladder_raises_a_crit_alert(self):
        raw = base_raw()
        raw["snapshots"] = {"app01_data": []}
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertEqual(host["readiness"]["state"], "drift")
        self.assertTrue(any(a["level"] == "crit" and "Locked snapshots" in a["text"] for a in host["alerts"]),
                        host["alerts"])


class TieringTest(unittest.TestCase):
    """SSD tier and capacity pool: per file system (CloudWatch StorageUsed by tier) and per volume (ONTAP footprints)."""

    def test_the_capacity_pool_is_read_from_cloudwatch_by_tier(self):
        cli = RecordingCli()
        collector.fetch_raw(cli, CFG, NOW)
        call = next(a for s, o, a in cli.calls if o == "get-metric-data")
        queries = {q["Id"]: q for q in json.loads(call[1])}
        for qid, tier in (("used", "SSD"), ("pool", "StandardCapacityPool")):
            dims = {d["Name"]: d["Value"] for d in queries[qid]["MetricStat"]["Metric"]["Dimensions"]}
            self.assertEqual((dims["StorageTier"], dims["DataType"]), (tier, "All"))
            self.assertTrue(queries[qid]["ReturnData"])
            self.assertEqual(queries[qid]["MetricStat"]["Metric"]["MetricName"], "StorageUsed")

    def test_file_system_capacity_pool_in_the_payload(self):
        raw = base_raw()
        self.assertIsNone(collector.build_status(raw, CFG, NOW)["fsxn"]["capacity"]["poolUsedGiB"])  # no data: not configured
        raw["metrics"]["pool"] = [3 * 1024 ** 3]
        cap = collector.build_status(raw, CFG, NOW)["fsxn"]["capacity"]
        self.assertEqual(cap["poolUsedGiB"], 3.0)
        self.assertEqual(cap["usedGiB"], 200.0)  # the SSD figure is unchanged

    def test_two_hour_tier_series_for_the_trend(self):
        raw = base_raw()
        m = collector.build_status(raw, CFG, NOW)["fsxn"]["metrics"]
        self.assertEqual((m["ssdUsed"], m["poolUsed"]), ([200.0], []))  # no pool data: an empty series, never zeros
        raw["metrics"]["used"] = [100 * 1024 ** 3, 110 * 1024 ** 3]
        raw["metrics"]["pool"] = [5 * 1024 ** 3, 7 * 1024 ** 3, 9 * 1024 ** 3]
        m = collector.build_status(raw, CFG, NOW)["fsxn"]["metrics"]
        self.assertEqual((m["ssdUsed"], m["poolUsed"]), ([100.0, 110.0], [5.0, 7.0, 9.0]))

    def test_the_capacity_pool_never_changes_file_system_health(self):
        """The pool has no size to fill, so it raises no alert: health follows the SSD tier only."""
        base = {"capacity": {"totalGiB": 1000, "usedGiB": 500}, "metrics": {"latency": [0.4]}, "nodes": [], "lifs": []}
        with_pool = {**base, "capacity": {**base["capacity"], "poolUsedGiB": 90000}}
        self.assertEqual(collector.fs_health(base, False), "ok")
        self.assertEqual(collector.fs_health(with_pool, False), "ok")
        self.assertEqual(collector.fs_health({**with_pool, "capacity": {"totalGiB": 1000, "usedGiB": 860, "poolUsedGiB": 0}}, False), "crit")

    def test_ontap_is_asked_for_the_volume_footprints_and_tiering_policy(self):
        seen = {}

        class Cli:
            def ontap_get(self, reqs):
                seen["fields"] = next(r["params"]["fields"] for r in reqs if r["path"] == "/storage/volumes")
                return [{} for _ in reqs]
        collector._ontap_batch(Cli(), {"svm": "svm1"})
        for field in ("space.performance_tier_footprint", "space.capacity_tier_footprint", "tiering.policy"):
            self.assertIn(field, seen["fields"])

    def test_volume_tier_split(self):
        raw = base_raw()
        raw["volumes"][0]["space"].update({"performance_tier_footprint": 30 * 1024 ** 3, "capacity_tier_footprint": 10 * 1024 ** 3})
        raw["volumes"][0]["tiering"] = {"policy": "auto"}
        v = {x["name"]: x for x in collector.build_status(raw, CFG, NOW)["volumes"]}
        self.assertEqual(v["app01_data"]["tier"], {"ssdGiB": 30.0, "poolGiB": 10.0, "policy": "auto"})

    def test_volume_without_footprints_has_no_tier_never_a_fake_zero(self):
        v = {x["name"]: x for x in collector.build_status(base_raw(), CFG, NOW)["volumes"]}
        self.assertIsNone(v["app01_data"]["tier"])

    def test_a_volume_with_everything_on_ssd_reports_zero_pool(self):
        raw = base_raw()
        raw["volumes"][0]["space"].update({"performance_tier_footprint": 40 * 1024 ** 3, "capacity_tier_footprint": 0})
        raw["volumes"][0]["tiering"] = {"policy": "none"}
        tier = {x["name"]: x for x in collector.build_status(raw, CFG, NOW)["volumes"]}["app01_data"]["tier"]
        self.assertEqual((tier["ssdGiB"], tier["poolGiB"], tier["policy"]), (40.0, 0.0, "none"))


class ReadinessStatusTest(unittest.TestCase):
    def test_readiness_in_status(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        r = st["hosts"][0]["readiness"]
        self.assertEqual(r["state"], "ready", r["checks"])
        self.assertEqual(len(r["checks"]), 13)
        self.assertEqual(st["readiness"]["counts"], {"ready": 1})

    def test_auto_replicate_new_disks_on_shows_as_an_agent_warning_in_the_status(self):
        raw = base_raw()
        raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]["replicationConfig"] = {"autoReplicateNewDisks": True}
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        agent = next(c for c in host["readiness"]["checks"] if c["id"] == "agent")
        self.assertEqual(agent["status"], "warn")
        self.assertEqual(host["readiness"]["state"], "warn")

    def test_drift_raises_alert(self):
        raw = base_raw()
        raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]["launchTemplate"]["NetworkInterfaces"][0]["Groups"] = ["sg-prod"]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertEqual(host["readiness"]["state"], "drift")
        self.assertEqual(host["health"], "crit")
        self.assertTrue(any(a["level"] == "crit" and a["text"].startswith("readiness:") for a in host["alerts"]))

    def test_overdue_drill_is_a_warn_alert(self):
        raw = base_raw()
        raw["jobs"] = [dict(raw["jobs"][0], creationDateTime="2024-12-05T12:00:00Z")]  # 36 days before NOW
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertTrue(any(a["level"] == "warn" and "readiness: Last drill" in a["text"] and "overdue" in a["text"]
                            for a in host["alerts"]), host["alerts"])

    def test_never_drilled_is_untested_without_an_alert(self):
        raw = base_raw()
        raw["jobs"] = []
        st = collector.build_status(raw, CFG, NOW)
        host = st["hosts"][0]
        self.assertEqual(host["readiness"]["state"], "untested")
        self.assertFalse(any(a["text"].startswith("readiness:") for a in host["alerts"]), host["alerts"])
        self.assertEqual(st["readiness"]["counts"], {"untested": 1})

    def test_read_error_marks_check_unknown(self):
        raw = base_raw()
        raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]["launchTemplate"] = None
        raw["readiness"]["errors"] = ["readiness s-0bbbbbbbbbbbbbbbb describe-launch-template-versions: AccessDenied"]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        lt = next(c for c in host["readiness"]["checks"] if c["id"] == "launchTemplate")
        self.assertEqual(lt["status"], "unknown")
        self.assertFalse(any(a["text"].startswith("readiness: Launch template") for a in host["alerts"]))

    def test_progress_only_host_listed(self):
        raw = base_raw()
        rec = {"v": 1, "host": "SQL02", "instanceId": "i-0cccccccccccccccc", "status": "running", "step": 2,
               "stepName": "agent", "startedAt": "2025-01-10T11:50:00Z", "updatedAt": "2025-01-10T11:58:00Z",
               "error": None, "preflight": {"at": "2025-01-10T11:51:00Z", "result": "pass", "checks": []}}
        raw["onboardingParams"] = [{"Name": "/drs-fsxn/onboarding/sql02", "Value": json.dumps(rec)},
                                   {"Name": "/drs-fsxn/onboarding/BAD01", "Value": "{not json"}]
        st = collector.build_status(raw, CFG, NOW)
        hosts = {h["hostname"]: h for h in st["hosts"]}
        self.assertEqual(hosts["SQL02"]["readiness"]["state"], "onboarding")
        self.assertEqual(hosts["SQL02"]["readiness"]["progress"]["step"], 2)
        self.assertEqual(hosts["SQL02"]["health"], "ok")
        self.assertIn("BAD01", hosts)  # malformed record: host still listed
        self.assertEqual(next(c for c in hosts["BAD01"]["readiness"]["checks"] if c["id"] == "preflight")["status"],
                         "pending")
        self.assertEqual(hosts["APP01"]["readiness"]["state"], "ready")

    def test_syncing_host_has_no_readiness_alerts(self):
        """#104: an initial sync is expected work: state syncing, progress in the check, no readiness alert."""
        raw = base_raw()
        raw["jobs"] = []
        raw["sourceServers"][0]["dataReplicationInfo"] = {
            "dataReplicationState": "CREATING_SNAPSHOT", "lagDuration": None,
            "replicatedDisks": [{"deviceName": "d0", "totalStorageBytes": 100, "replicatedStorageBytes": 100, "backloggedStorageBytes": 48}]}
        st = collector.build_status(raw, CFG, NOW)
        host = st["hosts"][0]
        self.assertEqual(host["readiness"]["state"], "syncing")
        rep = next(c for c in host["readiness"]["checks"] if c["id"] == "replication")
        self.assertEqual((rep["status"], rep["progress"]["pct"]), ("running", 52))
        self.assertFalse(any(a["text"].startswith("readiness:") for a in host["alerts"]), host["alerts"])
        self.assertEqual(st["readiness"]["counts"], {"syncing": 1})

    def test_drill_waiting_for_the_post_launch_action_is_not_a_failure(self):
        """Live-lab bug: the job is COMPLETED at launch; the page said 'failed' while DRS had not started the action."""
        raw = base_raw()
        raw["jobs"] = [{"jobID": "drsjob-0eeeeeeeeeeeeeeee", "type": "LAUNCH", "initiatedBy": "START_DRILL", "status": "COMPLETED",
                        "creationDateTime": "2025-01-10T11:30:00Z", "endDateTime": "2025-01-10T11:50:00Z",
                        "participatingServers": [{"sourceServerID": "s-0bbbbbbbbbbbbbbbb", "launchStatus": "LAUNCHED",
                                                  "launchActionsStatus": {"runs": [{"action": {"name": "FSxN attach LUNs"}}]}}]}]
        host = collector.build_status(raw, CFG, NOW)["hosts"][0]
        self.assertEqual(host["readiness"]["state"], "drilling")
        self.assertEqual(host["drillJob"]["launchStatus"], "LAUNCHED")
        self.assertIn("SSM agent", host["drillJob"]["phase"])
        self.assertFalse(any("failed" in a["text"] for a in host["alerts"]), host["alerts"])

    def test_drill_job_in_progress_before_the_instance_exists(self):
        """The first ~15 min of a drill are DRS converting the disk: no drill instance yet, but the job is running."""
        raw = base_raw()
        raw["recoveryInstances"] = []
        raw["instances"] = [i for i in raw["instances"] if i["InstanceId"] != DRILL]
        raw["jobs"] = [{"jobID": "drsjob-0eeeeeeeeeeeeeeee", "type": "LAUNCH", "initiatedBy": "START_DRILL",
                        "status": "STARTED", "creationDateTime": "2025-01-10T11:45:00Z",
                        "participatingServers": [{"sourceServerID": "s-0bbbbbbbbbbbbbbbb", "launchStatus": "PENDING"}]}]
        st = collector.build_status(raw, CFG, NOW)
        host = st["hosts"][0]
        self.assertEqual(host["state"], "drill")
        self.assertEqual(host["drillJob"]["phase"], "DRS is converting the replicated disk")
        self.assertEqual(host["drillJob"]["elapsedMinutes"], 15)
        self.assertEqual(host["readiness"]["state"], "drilling")
        self.assertEqual(st["readiness"]["counts"], {"drilling": 1})
        self.assertFalse(any(a["text"].startswith("readiness:") for a in host["alerts"]), host["alerts"])
        done = collector.build_status(base_raw(), CFG, NOW)["hosts"][0]
        self.assertIsNone(done["drillJob"])

    def test_events_stay_24h(self):
        raw = base_raw()
        old = dict(raw["jobs"][0], jobID="drsjob-0dddddddddddddddd", creationDateTime="2025-01-07T12:00:00Z")
        raw["jobs"] = [old]
        st = collector.build_status(raw, CFG, NOW)
        self.assertFalse(any("drsjob-0dddddddddddddddd" in e["text"] for e in st["events"]))
        drill = next(c for c in st["hosts"][0]["readiness"]["checks"] if c["id"] == "lastDrill")
        self.assertEqual(drill["status"], "pass")

    def test_fetch_includes_progress_instances(self):
        class Cli(RecordingCli):
            def call(self, service, op, *args):
                if (service, op) == ("ssm", "get-parameters-by-path") and "/drs-fsxn/onboarding" in args:
                    self.calls.append((service, op, args))
                    return {"Parameters": [{"Name": "/drs-fsxn/onboarding/SQL02",
                                            "Value": json.dumps({"v": 1, "instanceId": "i-0cccccccccccccccc"})}]}
                return super().call(service, op, *args)
        cli = Cli()
        collector.fetch_raw(cli, CFG, NOW)
        flt = next(json.loads(a[1]) for s, o, a in cli.calls if o == "describe-instances")
        self.assertIn("i-0cccccccccccccccc", flt[0]["Values"])

class FinalReviewTest(unittest.TestCase):
    def test_malformed_progress_records_do_not_fail_the_page(self):
        """Final review I-1: non-object JSON or a non-string instanceId must not raise."""
        raw = base_raw()
        raw["onboardingParams"] = [{"Name": "/drs-fsxn/onboarding/LIST01", "Value": "[1]"},
                                   {"Name": "/drs-fsxn/onboarding/OBJ01", "Value": json.dumps({"v": 2, "instanceId": {}})},
                                   {"Name": "/drs-fsxn/onboarding/LST02", "Value": json.dumps(
                                       {"v": 1, "status": "running", "step": 1, "instanceId": ["i-0aaaaaaaaaaaaaaaa"]})}]
        hosts = {h["hostname"]: h for h in collector.build_status(raw, CFG, NOW)["hosts"]}
        self.assertTrue({"LIST01", "OBJ01", "LST02", "APP01"} <= set(hosts))
        self.assertIsNone(hosts["LST02"]["productionInstanceId"])

        class Cli(RecordingCli):
            def call(self, service, op, *args):
                if (service, op) == ("ssm", "get-parameters-by-path") and "/drs-fsxn/onboarding" in args:
                    return {"Parameters": raw["onboardingParams"]}
                return super().call(service, op, *args)
        collector.fetch_raw(Cli(), CFG, NOW)  # must not raise

    def test_failed_base_reads_are_unknown_not_drift(self):
        """Final review I-3: a failed existing read makes the dependent checks unknown, not crit."""
        for key, ids in (("sourceServers", {"agent", "replication", "launchTemplate", "launchConfig", "postLaunch", "lastDrill"}),
                         ("instances", {"tag"}), ("jobs", {"lastDrill"})):
            raw = base_raw()
            raw[key] = None
            raw["errors"] = [f"{key}: Throttling"]
            host = collector.build_status(raw, CFG, NOW)["hosts"][0]
            st = {c["id"]: c["status"] for c in host["readiness"]["checks"]}
            for cid in ids:
                self.assertEqual(st[cid], "unknown", (key, cid))
            self.assertFalse(any(a["text"].startswith("readiness:") for a in host["alerts"]), (key, host["alerts"]))

    def test_progress_change_invalidates_readiness_cache(self):
        """Final review I-4: configure-drs.sh runs after the id set settled; a progress update must refetch."""
        cli, now = RecordingCli(), [1000.0]
        f = collector.ReadinessFetcher(cli, ttl=300, clock=lambda: now[0])
        f.get(["s-1"], version=("running", 2))
        f.get(["s-1"], version=("running", 2))
        self.assertEqual(len(cli.calls), 4)
        f.get(["s-1"], version=("done", 4))
        self.assertEqual(len(cli.calls), 8)

    def test_fetch_raw_passes_progress_version(self):
        class Stub:
            def get(self, ids, version=None):
                self.version = version
                return {"bySource": {}, "errors": []}

        class Cli(RecordingCli):
            def call(self, service, op, *args):
                if (service, op) == ("ssm", "get-parameters-by-path") and "/drs-fsxn/onboarding" in args:
                    return {"Parameters": [{"Name": "/drs-fsxn/onboarding/SQL02", "Value": self.value}]}
                return super().call(service, op, *args)
        a, b, stub = Cli(), Cli(), Stub()
        a.value, b.value = '{"v": 1, "status": "running"}', '{"v": 1, "status": "done"}'
        collector.fetch_raw(a, CFG, NOW, readiness=stub)
        v1 = stub.version
        collector.fetch_raw(b, CFG, NOW, readiness=stub)
        self.assertNotEqual(v1, stub.version)

    def test_jobs_window_covers_drill_limit(self):
        """Final review I-5: a drill limit above 30 days must widen the DRS job window."""
        cli = RecordingCli()
        collector.fetch_raw(cli, dict(CFG, drillMaxAgeDays=60), NOW)
        jobs = next(a for s, o, a in cli.calls if o == "describe-jobs")
        self.assertEqual(json.loads(jobs[1])["fromDate"], "2024-11-10T12:00:00Z")  # 61 days before NOW

class RecordingCli:
    """Answers every read; one source server; records calls. `fail` = set of (service, op) that raise."""

    def __init__(self, fail=()):
        self.calls, self.fail = [], set(fail)

    def call(self, service, op, *args):
        self.calls.append((service, op, args))
        if (service, op) in self.fail:
            raise RuntimeError(f"{op} AccessDenied")
        if (service, op) == ("drs", "describe-source-servers"):
            return {"items": [{"sourceServerID": "s-0bbbbbbbbbbbbbbbb"}]}
        if (service, op) == ("drs", "get-launch-configuration"):
            return {"postLaunchEnabled": True, "ec2LaunchTemplateID": "lt-0123456789abcdef0"}
        if (service, op) == ("drs", "get-replication-configuration"):
            return {"autoReplicateNewDisks": False, "stagingAreaSubnetId": "subnet-0aaaaaaaaaaaaaaaa"}
        if (service, op) == ("drs", "list-launch-actions"):
            return {"items": [{"name": "FSxN attach LUNs"}]}
        if (service, op) == ("ec2", "describe-launch-template-versions"):
            return {"LaunchTemplateVersions": [{"LaunchTemplateData": {"MetadataOptions": {"HttpTokens": "required"}}}]}
        return {"Parameters": [], "items": [], "FileSystems": [{}], "MetricDataResults": [],
                "AutomationExecutionMetadataList": [], "Reservations": [], "Volumes": [], "Subnets": []}

    def ontap_get(self, requests):
        return [{"records": []} for _ in requests]


class AutomationCli(RecordingCli):
    """RecordingCli with automation executions: each document has two; `bad` execution ids fail to read."""

    def __init__(self, fail=(), bad=()):
        super().__init__(fail)
        self.bad = set(bad)

    def call(self, service, op, *args):
        if (service, op) == ("ssm", "describe-automation-executions") and (service, op) not in self.fail:
            self.calls.append((service, op, args))
            doc = json.loads(args[1])[0]["Values"][0]
            return {"AutomationExecutionMetadataList": [
                {"AutomationExecutionId": f"{doc}-{n}", "ExecutionStartTime": f"2025-01-10T11:0{n}:00+00:00"}
                for n in (1, 2)]}
        if (service, op) == ("ssm", "get-automation-execution"):
            self.calls.append((service, op, args))
            if args[1] in self.bad:
                raise RuntimeError("ThrottlingException: Rate exceeded")
            return {"AutomationExecution": {"AutomationExecutionId": args[1], "AutomationExecutionStatus": "Success",
                                            "ExecutionStartTime": "2025-01-10T11:00:00+00:00",
                                            "Parameters": {"InstanceId": ["i-0123456789abcdef0"]}}}
        return super().call(service, op, *args)


class ManyAutomationsCli(RecordingCli):
    """#288: `n` executions of one document, one per instance; the oldest failed. `running` ids are still in progress."""

    def __init__(self, n, running=()):
        super().__init__(())
        self.n, self.running = n, set(running)

    def call(self, service, op, *args):
        if (service, op) == ("ssm", "describe-automation-executions"):
            self.calls.append((service, op, args))
            return {"AutomationExecutionMetadataList": [
                {"AutomationExecutionId": f"e{k:02d}", "ExecutionStartTime": f"2025-01-10T11:{k:02d}:00+00:00"}
                for k in range(self.n)]}
        if (service, op) == ("ssm", "get-automation-execution"):
            self.calls.append((service, op, args))
            k = int(args[1][1:])
            status = "InProgress" if args[1] in self.running else "Failed" if k == 0 else "Success"
            return {"AutomationExecution": {"AutomationExecutionId": args[1], "AutomationExecutionStatus": status,
                                            "Parameters": {"InstanceId": [f"i-0{k:016x}"]}}}
        return super().call(service, op, *args)


class ManyAutomationsTest(unittest.TestCase):
    def reads(self, cli):
        return [a[1] for s, o, a in cli.calls if o == "get-automation-execution"]

    def test_an_old_failed_run_is_not_dropped_by_newer_ones(self):
        out, errors = collector._automations(ManyAutomationsCli(22), "d", NOW)
        self.assertEqual(len(out), 22)
        self.assertEqual(out[-1]["AutomationExecutionStatus"], "Failed")
        self.assertEqual(errors, [])

    def test_finished_executions_are_read_once(self):
        cli = ManyAutomationsCli(5, running={"e04"})
        collector._automations(cli, "d", NOW)
        cli.calls.clear()
        out, _ = collector._automations(cli, "d", NOW)
        self.assertEqual(self.reads(cli), ["e04"])  # only the one still in progress is read again
        self.assertEqual(len(out), 5)

    def test_reads_per_refresh_are_bounded_and_the_rest_follow(self):
        cli = ManyAutomationsCli(collector.MAX_EXECUTION_READS + 5)
        out, errors = collector._automations(cli, "d", NOW)
        self.assertEqual(len(self.reads(cli)), collector.MAX_EXECUTION_READS)
        self.assertTrue(any("5 older executions not read yet" in e for e in errors))
        cli.calls.clear()
        out, errors = collector._automations(cli, "d", NOW)
        self.assertEqual(len(self.reads(cli)), 5)
        self.assertEqual((len(out), errors), (collector.MAX_EXECUTION_READS + 5, []))


class SharedAutomationsTest(unittest.TestCase):
    """#251: backends of one orchestrator share its automation document; read it once per refresh."""

    A = {"name": "default", "fsxId": "fs-0eeeeeeeeeeeeeeee", "automationDoc": "d1"}
    B = {"name": "secondary", "fsxId": "fs-0ffffffffffffffff", "paramPrefix": "/drs-fsxn-secondary",
         "automationDoc": "d1"}
    C = {"name": "other", "fsxId": "fs-0dddddddddddddddd", "paramPrefix": "/other", "automationDoc": "d2"}

    def described(self, cli):
        return sorted(json.loads(a[1])[0]["Values"][0] for s, o, a in cli.calls
                      if o == "describe-automation-executions")

    def test_collect_reads_each_automation_document_once(self):
        cli = AutomationCli()
        collector.collect(lambda b: cli, CFG, [self.A, self.B, self.C], NOW)
        self.assertEqual(self.described(cli), ["d1", "d2"])
        self.assertEqual(len([c for c in cli.calls if c[1] == "get-automation-execution"]), 4)

    def test_every_backend_gets_its_documents_executions(self):
        cli = AutomationCli()
        shared = collector.fetch_shared(cli, CFG, NOW, automation_docs=["d1", "d2"])
        for backend, doc in ((self.A, "d1"), (self.B, "d1"), (self.C, "d2")):
            raw = collector.fetch_raw(cli, collector.backend_cfg(CFG, backend), NOW, shared=shared)
            self.assertEqual([e["AutomationExecutionId"] for e in raw["automations"]], [f"{doc}-2", f"{doc}-1"])
            self.assertEqual(raw["errors"], [])
        self.assertEqual(self.described(cli), ["d1", "d2"])

    def test_a_failed_execution_read_keeps_the_others(self):
        cli = AutomationCli(bad={"d1-2"})
        shared = collector.fetch_shared(cli, CFG, NOW, automation_docs=["d1"])
        self.assertEqual([e["AutomationExecutionId"] for e in shared["automations"]["d1"]], ["d1-1"])
        self.assertEqual(len(shared["errors"]), 1)
        self.assertIn("automations: 1 of 2 executions unread", shared["errors"][0])
        self.assertIn("Rate exceeded", shared["errors"][0])
        raw = collector.fetch_raw(AutomationCli(bad={"drs-fsxn-attach-1"}), CFG, NOW)
        self.assertEqual([e["AutomationExecutionId"] for e in raw["automations"]], ["drs-fsxn-attach-2"])
        self.assertTrue(any("1 of 2 executions unread" in e for e in raw["errors"]))

    def test_a_failed_shared_read_is_reported_once_not_per_backend(self):
        cli = AutomationCli(fail={("ssm", "describe-automation-executions")})
        fleet = collector.collect(lambda b: cli, CFG, [self.A, self.B], NOW)
        auto = [e for e in fleet["errors"] if "automations" in e]
        self.assertEqual(len(auto), 1, fleet["errors"])
        self.assertFalse(auto[0].startswith("["))

    def test_fleet_drops_the_other_backends_reading_of_a_run_on_a_production_instance(self):  # #325
        a = collector.build_status(base_raw(), CFG, NOW)
        b = collector.build_status(second_raw(), CFG, NOW)
        src = next(i["instanceId"] for h in a["hosts"] for i in h["instances"] if i["role"] == "source")
        rejected = {"time": NOW.isoformat(), "level": "warn",
                    "text": f"attach Automation started for production instance {src}: rejected (fail-closed), production untouched"}
        failed = {"time": NOW.isoformat(), "level": "error", "text": f"post-launch attach on {src}: Failed"}
        other = {"time": NOW.isoformat(), "level": "error", "text": "post-launch attach on i-0eeeeeeeeeeeeeeee: Failed"}
        a["events"].append(rejected)
        b["events"] += [failed, other]
        fleet = collector.build_fleet([({"name": "a", "fsxId": "fs-a"}, a), ({"name": "b", "fsxId": "fs-b"}, b)], NOW)
        self.assertIn(rejected, fleet["events"])
        self.assertNotIn(failed, fleet["events"])
        self.assertIn(other, fleet["events"])  # a real drill instance's failure stays

    def test_fleet_shows_an_event_the_backends_share_once(self):
        a = collector.build_status(base_raw(), CFG, NOW)
        b = collector.build_status(second_raw(), CFG, NOW)
        shared_event = {"time": NOW.isoformat(), "level": "info", "text": "DRS launch job drsjob-1 (start_drill) started"}
        a["events"].append(dict(shared_event))
        b["events"].append(dict(shared_event))
        fleet = collector.build_fleet([({"name": "a", "fsxId": "fs-a"}, a), ({"name": "b", "fsxId": "fs-b"}, b)], NOW)
        self.assertEqual(sum(1 for e in fleet["events"] if e == shared_event), 1)


class ReadinessFetchTest(unittest.TestCase):
    def test_fetch_raw_reads_onboarding_and_readiness(self):
        cli = RecordingCli()
        raw = collector.fetch_raw(cli, CFG, NOW)
        ops = [(s, o) for s, o, _ in cli.calls]
        self.assertIn(("ssm", "get-parameters-by-path"), ops)
        self.assertTrue(any(a[:2] == ("--path", "/drs-fsxn/onboarding") for s, o, a in cli.calls))
        jobs = next(a for s, o, a in cli.calls if o == "describe-jobs")
        self.assertEqual(json.loads(jobs[1])["fromDate"], "2024-12-10T12:00:00Z")  # 31 days before NOW
        self.assertIn(("drs", "get-launch-configuration", ("--source-server-id", "s-0bbbbbbbbbbbbbbbb")), cli.calls)
        self.assertIn(("drs", "list-launch-actions", ("--resource-id", "s-0bbbbbbbbbbbbbbbb")), cli.calls)
        self.assertIn(("ec2", "describe-launch-template-versions",
                       ("--launch-template-id", "lt-0123456789abcdef0", "--versions", "$Default")), cli.calls)
        got = raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]
        self.assertTrue(got["launchConfig"]["postLaunchEnabled"])
        self.assertEqual(got["launchActions"], [{"name": "FSxN attach LUNs"}])
        self.assertEqual(got["launchTemplate"], {"MetadataOptions": {"HttpTokens": "required"}})
        self.assertIn(("drs", "get-replication-configuration", ("--source-server-id", "s-0bbbbbbbbbbbbbbbb")), cli.calls)
        self.assertFalse(got["replicationConfig"]["autoReplicateNewDisks"])
        self.assertEqual(raw["errors"], [])

    def test_an_unreadable_replication_configuration_leaves_only_that_value_none(self):
        cli = RecordingCli(fail={("drs", "get-replication-configuration")})
        raw = collector.fetch_raw(cli, CFG, NOW)
        got = raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]
        self.assertIsNone(got["replicationConfig"])
        self.assertTrue(got["launchConfig"])  # the other reads are untouched
        self.assertTrue(any("get-replication-configuration" in e for e in raw["readiness"]["errors"]))

    def test_readiness_fetcher_caches(self):
        cli, now = RecordingCli(), [1000.0]
        f = collector.ReadinessFetcher(cli, ttl=300, clock=lambda: now[0])
        f.get(["s-1"])
        f.get(["s-1"])
        self.assertEqual(len(cli.calls), 4)  # four reads per source server: launch and replication configuration, actions, template
        f.get(["s-1", "s-2"])  # changed id set refetches
        self.assertEqual(len(cli.calls), 12)
        now[0] += 301
        f.get(["s-1", "s-2"])
        self.assertEqual(len(cli.calls), 20)

    def test_a_result_with_failed_reads_is_kept_only_briefly(self):  # #325
        cli, now = RecordingCli(fail={("ec2", "describe-launch-template-versions")}), [1000.0]
        f = collector.ReadinessFetcher(cli, ttl=300, clock=lambda: now[0])
        self.assertTrue(f.get(["s-1"])["errors"])
        n = len(cli.calls)
        now[0] += collector.ERROR_TTL_SECONDS - 1
        f.get(["s-1"])
        self.assertEqual(len(cli.calls), n)  # still within the short window
        now[0] += 2
        cli.fail.clear()
        self.assertEqual(f.get(["s-1"])["errors"], [])  # read again, well before the 300 s TTL
        self.assertGreater(len(cli.calls), n)

    def test_readiness_read_error_is_partial(self):
        cli = RecordingCli(fail={("ec2", "describe-launch-template-versions")})
        raw = collector.fetch_raw(cli, CFG, NOW)
        got = raw["readiness"]["bySource"]["s-0bbbbbbbbbbbbbbbb"]
        self.assertIsNone(got["launchTemplate"])
        self.assertIsNotNone(got["launchConfig"])
        self.assertIsNotNone(got["launchActions"])
        self.assertEqual(len(raw["errors"]), 1)
        self.assertIn("readiness s-0bbbbbbbbbbbbbbbb describe-launch-template-versions", raw["errors"][0])

    def test_injected_fetcher_is_used(self):
        class Stub:
            def get(self, ids, version=None):
                self.ids = ids
                return {"bySource": {}, "errors": ["readiness x: boom"]}
        stub = Stub()
        raw = collector.fetch_raw(RecordingCli(), CFG, NOW, readiness=stub)
        self.assertEqual(stub.ids, ["s-0bbbbbbbbbbbbbbbb"])
        self.assertIn("readiness x: boom", raw["errors"])

class SharedFetchTest(unittest.TestCase):
    def test_shared_skips_drs_reads_and_restricts_readiness_ids(self):
        seen = {}

        class Stub:
            def get(self, ids, version=None):
                seen["ids"] = ids
                return {"bySource": {}, "errors": []}
        servers = [{"sourceServerID": f"s-0{c}{c}", "sourceProperties": {"identificationHints": {
            "awsInstanceID": f"i-0{c * 16}", "hostname": f"h{c}.corp"}}} for c in "abc"]
        shared = {"sourceServers": servers, "recoveryInstances": [], "jobs": [], "errors": []}
        params = [{"Name": f"{CFG['paramPrefix']}/host/H{c.upper()}", "Value": json.dumps(
            {"hostname": f"H{c.upper()}", "instanceId": f"i-0{c * 16}"})} for c in "ab"]

        class Cli(RecordingCli):
            def call(self, service, op, *args):
                out = super().call(service, op, *args)
                if (service, op) == ("ssm", "get-parameters-by-path") and args[1].endswith("/host"):
                    return {"Parameters": params}
                return out
        cli = Cli()
        raw = collector.fetch_raw(cli, CFG, NOW, readiness=Stub(), shared=shared)
        self.assertEqual(seen["ids"], ["s-0aa", "s-0bb"])
        self.assertEqual(raw["sourceServers"], servers)
        self.assertFalse([c for c in cli.calls if c[0] == "drs" and c[1].startswith("describe-")])

    def test_without_shared_drs_is_read(self):
        cli = RecordingCli()
        collector.fetch_raw(cli, CFG, NOW)
        self.assertTrue([c for c in cli.calls if c[:2] == ("drs", "describe-jobs")])

    def test_fetch_shared_reports_errors(self):
        cli = RecordingCli(fail={("drs", "describe-jobs")})
        shared = collector.fetch_shared(cli, CFG, NOW)
        self.assertIsNone(shared["jobs"])
        self.assertEqual(len(shared["errors"]), 1)
        self.assertTrue(shared["errors"][0].startswith("jobs: "))
        self.assertIsNotNone(shared["sourceServers"])


def second_raw(fs_id="fs-0ffffffffffffffff", host="APP01", used_gib=200):
    """A second backend's raw read: same fixture, other file system, host name as given."""
    raw = json.loads(json.dumps(base_raw()))
    raw["fileSystem"]["FileSystemId"] = fs_id
    raw["hostParams"][0]["Value"] = json.dumps({**json.loads(raw["hostParams"][0]["Value"]), "hostname": host})
    raw["metrics"]["used"] = [used_gib * 1024 ** 3]
    return raw


SAME = "fs-0eeeeeeeeeeeeeeee"
CFG2 = {**CFG, "svm": "svm2"}
SVM_A, SVM_B = {"name": "be-a", "fsxId": SAME}, {"name": "be-b", "fsxId": SAME}


def two_svms(raw_a=None, raw_b=None):
    """Two backends reading two SVMs of one file system."""
    return [(SVM_A, collector.build_status(raw_a or base_raw(), CFG, NOW)),
            (SVM_B, collector.build_status(raw_b or second_raw(SAME, "APP02", 300), CFG2, NOW))]


def unread(svm):
    return {"generatedAt": NOW.isoformat(), "region": "ap-southeast-1", "errors": ["read failed: x"],
            "fsxn": {"id": SAME, "svm": svm}, "volumes": [], "hosts": [], "events": [],
            "readiness": {"counts": {}}, "readFailed": True}


class OneFileSystemSeveralSvmsTest(unittest.TestCase):
    def test_one_entry_and_capacity_counted_once(self):
        fleet = collector.build_fleet(two_svms(), NOW)
        (fs,) = fleet["fileSystems"]
        self.assertEqual(fs["svms"], [{"name": "svm1", "backend": "be-a", "readFailed": False},
                                      {"name": "svm2", "backend": "be-b", "readFailed": False}])
        self.assertNotIn("svm", fs)
        self.assertEqual(fs["capacity"]["usedGiB"], 200.0)  # not 300, not 500
        self.assertEqual([n["name"] for n in fs["nodes"]], ["FsxId1-01", "FsxId1-02"])
        self.assertEqual([x["svm"] for x in fs["lifs"]], ["svm1", "svm1", "svm2", "svm2"])
        self.assertEqual(sorted(v["svm"] for v in fleet["volumes"] if v["name"] == "app01_data"), ["svm1", "svm2"])
        self.assertEqual({v["fsId"] for v in fleet["volumes"]}, {SAME})
        self.assertEqual([(h["key"], h["svm"], h["fsIds"]) for h in fleet["hosts"]],
                         [("be-a/APP01", "svm1", [SAME]), ("be-b/APP02", "svm2", [SAME])])

    def test_without_cloudwatch_used_adds_up_every_svm(self):
        a, b = base_raw(), second_raw(SAME, "APP02")
        a["metrics"]["used"] = b["metrics"]["used"] = []
        (fs,) = collector.build_fleet(two_svms(a, b), NOW)["fileSystems"]
        self.assertEqual(fs["capacity"]["usedGiB"], 82.0)  # 40 + 1 GiB of volumes on each SVM

    def test_node_is_down_only_when_every_svm_says_so(self):
        a, b = base_raw(), second_raw(SAME, "APP02")
        a["lifs"][1]["state"] = "down"
        (fs,) = collector.build_fleet(two_svms(a, b), NOW)["fileSystems"]
        self.assertEqual([n["state"] for n in fs["nodes"]], ["up", "up"])
        self.assertEqual(fs["health"], "warn")
        b["lifs"][1]["state"] = "down"
        (fs,) = collector.build_fleet(two_svms(a, b), NOW)["fileSystems"]
        self.assertEqual([n["state"] for n in fs["nodes"]], ["up", "down"])

    def test_one_svm_unread_is_warn_and_the_read_one_supplies_the_file_system(self):
        ok = collector.build_status(base_raw(), CFG, NOW)
        for parts in ([(SVM_A, ok), (SVM_B, unread("svm2"))], [(SVM_B, unread("svm2")), (SVM_A, ok)]):
            (fs,) = collector.build_fleet(parts, NOW)["fileSystems"]
            self.assertEqual(fs["health"], "warn")
            self.assertEqual(fs["capacity"]["usedGiB"], 200.0)
            self.assertEqual({s["name"]: s["readFailed"] for s in fs["svms"]}, {"svm1": False, "svm2": True})
            self.assertEqual([s["backend"] for s in fs["svms"]], [p[0]["name"] for p in parts])

    def test_no_svm_read_is_unknown(self):
        (fs,) = collector.build_fleet([(SVM_A, unread("svm1")), (SVM_B, unread("svm2"))], NOW)["fileSystems"]
        self.assertEqual(fs["health"], "unknown")

    def test_a_failed_ontap_read_keeps_the_cloudwatch_used_figure(self):
        raw = base_raw()
        raw["volumes"] = None
        (fs,) = collector.build_fleet([(SVM_A, {**collector.build_status(raw, CFG, NOW), "readFailed": True})], NOW)["fileSystems"]
        self.assertEqual(fs["capacity"]["usedGiB"], 200.0)
        self.assertEqual(fs["health"], "unknown")

    def test_cloudwatch_read_by_an_unread_svm_still_counts(self):
        a, b = base_raw(), second_raw(SAME, "APP02")
        a["metrics"]["used"] = []
        b["volumes"] = None
        parts = [(SVM_A, collector.build_status(a, CFG, NOW)),
                 (SVM_B, {**collector.build_status(b, CFG2, NOW), "readFailed": True})]
        (fs,) = collector.build_fleet(parts, NOW)["fileSystems"]
        self.assertEqual(fs["capacity"]["usedGiB"], 200.0)  # not the 41 GiB of the read SVM's volumes

    def test_masking_covers_the_new_fields_and_keeps_drills_matchable(self):
        import redact
        out = redact.redact(collector.build_fleet(two_svms(), NOW), b"k")
        text = json.dumps(out)
        self.assertNotIn(SAME, text)
        self.assertNotIn(LIF_A, text)
        (fs,) = out["fileSystems"]
        self.assertEqual([s["name"] for s in fs["svms"]], ["svm1", "svm2"])
        self.assertEqual({v["fsId"] for v in out["volumes"]}, {fs["id"]})
        clone = next(v for v in out["volumes"] if v["kind"] == "clone")
        self.assertIn(clone["owner"], {i["instanceId"] for h in out["hosts"] for i in h["instances"]})


class FleetTest(unittest.TestCase):
    A = {"name": "drs-fsxn-a", "fsxId": "fs-0eeeeeeeeeeeeeeee"}
    B = {"name": "drs-fsxn-b", "fsxId": "fs-0ffffffffffffffff"}

    def parts(self):
        a = collector.build_status(base_raw(), CFG, NOW)
        b = collector.build_status(second_raw(), CFG, NOW)
        return [(self.A, a), (self.B, b)]

    def test_single_backend_equals_build_status_plus_new_fields(self):
        st = collector.build_status(base_raw(), CFG, NOW)
        fleet = collector.build_fleet([(self.A, st)], NOW)
        for key in ("generatedAt", "source", "region", "errors", "events", "readiness"):
            self.assertEqual(fleet[key], st[key], key)
        self.assertEqual(len(fleet["fileSystems"]), 1)
        self.assertEqual({k: v for k, v in fleet["fsxn"].items() if k not in ("backend", "health", "svms")},
                         {k: v for k, v in st["fsxn"].items() if k != "svm"})
        self.assertIs(fleet["fsxn"], fleet["fileSystems"][0])
        self.assertEqual([{k: v for k, v in h.items() if k not in ("key", "fsIds")} for h in fleet["hosts"]],
                         st["hosts"])
        self.assertEqual(fleet["hosts"][0]["key"], "drs-fsxn-a/APP01")
        self.assertEqual(fleet["hosts"][0]["fsIds"], ["fs-0eeeeeeeeeeeeeeee"])
        self.assertEqual([{k: v for k, v in x.items() if k != "fsId"} for x in fleet["volumes"]], st["volumes"])
        self.assertTrue(all(v["fsId"] == "fs-0eeeeeeeeeeeeeeee" for v in fleet["volumes"]))
        self.assertNotIn("readFailed", fleet)

    def test_two_backends_duplicate_hostname(self):
        fleet = collector.build_fleet(self.parts(), NOW)
        self.assertEqual(len(fleet["fileSystems"]), 2)
        self.assertEqual([h["key"] for h in fleet["hosts"]], ["drs-fsxn-a/APP01", "drs-fsxn-b/APP01"])
        self.assertEqual({v["fsId"] for v in fleet["volumes"]}, {"fs-0eeeeeeeeeeeeeeee", "fs-0ffffffffffffffff"})
        times = [e["time"] for e in fleet["events"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(sum(fleet["readiness"]["counts"].values()), 2)

    def test_errors_prefixed_with_several_backends(self):
        parts = self.parts()
        parts[1][1]["errors"] = ["metrics: boom"]
        self.assertEqual(collector.build_fleet(parts, NOW)["errors"], ["[drs-fsxn-b] metrics: boom"])

    def test_failed_backend_is_unknown_others_intact(self):
        def fetch(cli, cfg, now=None, readiness=None, shared=None):
            if cfg["backendName"] == "drs-fsxn-b":
                raise RuntimeError("ontap down")
            return base_raw()
        with mock.patch.object(collector, "fetch_raw", fetch), \
                mock.patch.object(collector, "fetch_shared", lambda *a, **k: {"errors": []}):
            fleet = collector.collect(lambda b: None, CFG, [self.A, self.B], NOW)
        health = {f["backend"]: f["health"] for f in fleet["fileSystems"]}
        self.assertEqual(health["drs-fsxn-b"], "unknown")
        self.assertEqual(health["drs-fsxn-a"], "ok")
        self.assertEqual([h["key"] for h in fleet["hosts"]], ["drs-fsxn-a/APP01"])
        self.assertTrue(any("drs-fsxn-b" in e and "ontap down" in e for e in fleet["errors"]))

    def test_collect_reads_shared_once(self):
        calls = []
        with mock.patch.object(collector, "fetch_shared", lambda *a, **k: calls.append(1) or {"errors": ["jobs: x"]}), \
                mock.patch.object(collector, "fetch_raw", lambda *a, **k: base_raw()):
            fleet = collector.collect(lambda b: None, CFG, [self.A, self.B], NOW)
        self.assertEqual(len(calls), 1)
        self.assertEqual(fleet["errors"], ["jobs: x"])

    def test_fs_health_table(self):
        def fs(pct, latency=None, takeover=None, lif="up"):
            return {"capacity": {"totalGiB": 100, "usedGiB": pct}, "metrics": {"latency": latency or []},
                    "nodes": [{"takeover": takeover}], "lifs": [{"state": lif}]}
        h = collector.fs_health
        self.assertEqual(h(fs(69), False), "ok")
        self.assertEqual(h(fs(70), False), "warn")
        self.assertEqual(h(fs(84), False), "warn")
        self.assertEqual(h(fs(85), False), "crit")
        self.assertEqual(h(fs(10, [5.1]), False), "warn")
        self.assertEqual(h(fs(10, [5.0]), False), "ok")
        self.assertEqual(h(fs(10, takeover="in_takeover"), False), "warn")
        self.assertEqual(h(fs(10, lif="down"), False), "warn")
        self.assertEqual(h(fs(10), True), "unknown")

    def test_redaction_of_fleet(self):
        import redact
        out = json.dumps(redact.redact(collector.build_fleet(self.parts(), NOW), b"k"))
        self.assertNotRegex(out, r"fs-[0-9a-f]{17}")
        self.assertNotIn(LIF_A, out)
        self.assertNotIn("fs-0eeeeeeeeeeeeeeee", out)


if __name__ == "__main__":
    unittest.main()
