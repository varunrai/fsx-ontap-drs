#!/usr/bin/env python3
"""Stateful fake `aws` CLI for hermetic script tests (no network, no credentials).

Logs every invocation as one line ("service operation args...") to $FAKE_AWS_LOG and keeps
state in the JSON file $FAKE_AWS_STATE. Read calls return canned JSON shaped like the
real CLI after the --query the scripts pass; mutating calls update the state so a rerun
sees the result. Unknown calls exit 99 so a test notices them.
"""
import json
import os
import re
import sys

HOST = os.environ.get("FAKE_HOST", "APP01")
IQN = os.environ.get("FAKE_IQN", "iqn.1991-05.com.microsoft:app01")
SID = "s-0123456789abcdef0"
LT = "lt-0123456789abcdef0"
INST = "i-0123456789abcdef0"


def opt(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


def out(v):
    print(v if isinstance(v, str) else json.dumps(v))


def ontap_body(st, path, params):
    """Canned ONTAP REST bodies in the real shapes (only the requested fields)."""
    if path.endswith("igroups"):
        # filtered by initiators.name
        return {"records": [] if st.get("no_igroup") or params.get("initiators.name") != IQN else
                [{"uuid": "11111111-2222-3333-4444-aaaaaaaaaaaa", "name": "ig_app01"}], "num_records": 1}
    if path.endswith("lun-maps"):
        # igroup carries name/uuid only, never initiators; filtered by igroup.name
        vols = st.get("lun_vols", ["data", "data"])  # one LUN per entry; #196 default: both LUNs in app01_data
        return {"records": [{"lun": {"name": f"/vol/app01_{v}/lun{i}"}, "igroup": {"name": "ig_app01"}}
                            for i, v in enumerate(vols)] if params.get("igroup.name") == "ig_app01" else [],
                "num_records": len(vols)}
    if "consistency-groups" in path:
        return {"records": [{"name": "cg_app01",
                             "volumes": [{"name": f"app01_{v}"} for v in st.get("cg_vols", ["data", "log"])]}]}
    if path == "/storage/volumes" and str(params.get("name", "")).startswith("drl_"):
        # #253: ONTAP has a drill clone until teardown deletes it (drill_gone_after), or while ontap_keeps names it
        n = params["name"]
        has = any(c[1] == n and n not in st.get("drill_gone_after", {}) for c in st.get("drill_clones", [])) \
            or n in st.get("ontap_keeps", [])
        return {"records": [{"uuid": "vu-d", "name": n}] if has else [], "num_records": 1 if has else 0}
    if path == "/storage/volumes":
        return {"records": [{"uuid": "vu-1", "name": "app01_data"}, {"uuid": "vu-2", "name": "app01_log"}]}
    if path.startswith("/storage/volumes/") and path.endswith("/snapshots"):
        locks = st.get("snap_locks")
        rec = {"name": "drsfsxn_hourly.0"}
        if locks:
            rec["snaplock_expiry_time"] = locks[0]
            if path.startswith("/storage/volumes/vu-2") and len(locks) > 1:
                st["snap_locks"] = locks[1:]  # the next check sees the next value
        return {"records": [rec]}
    if path == "/storage/luns":
        lun = {"name": "/vol/app01_data/lun0", "space": {"size": 10737418240}}
        if params.get("location.volume.uuid") == "vu-rt":
            return {"records": st.get("rt_luns", [{"name": "/vol/drsfsxn_rt_x/lun0", "space": {"size": 10737418240}}])}
        return {"records": [lun] if params.get("location.volume.uuid") == "vu-1" else []}
    if "interfaces" in path:
        return {"records": [{"ip": {"address": x}} for x in st.get("lif_addrs", ["198.51.100.10", "198.51.100.11"])]}
    raise AssertionError(f"unexpected ONTAP GET {path}")


def preflight_facts(st, p):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "src", "orchestrator"))
    from drs_fsxn.ontap import OntapError
    from drs_fsxn.preflight_facts import gather

    class FakeOntap:
        def get(self, path, **params):
            with open(os.environ["FAKE_AWS_LOG"] + ".ontap", "a") as f:
                f.write(f"GET {path} {json.dumps(params, separators=(',', ':'))}\n")
            if any(x in path for x in st.get("ontap_fail", [])):
                raise OntapError("GET failed: simulated")
            return ontap_body(st, path, params)

        def _no(self, *a, **k):
            raise AssertionError("preflight_facts must only GET")
        post = patch = delete = records = _no

    svm = p.get("svm") or st.get("configured_svm", "svm_cfg")
    facts = gather(FakeOntap(), svm, p["iqn"], p.get("consistencyGroup") or None)
    return facts if st.get("facts_without_svm") else {**facts, "svm": svm}  # #222: as the handler answers


def main(argv):
    with open(os.environ["FAKE_AWS_LOG"], "a") as f:
        f.write(" ".join(argv) + "\n")
    path = os.environ["FAKE_AWS_STATE"]
    with open(path) as f:
        st = json.load(f)
    svc, op = (argv + ["", ""])[:2]
    a = argv[2:]
    q = opt(a, "--query")
    rc = 0

    err = st.get("errors", {}).get(f"{svc} {op}")
    once = st.get("errors_once", {})  # "svc op" -> error for the next call only
    if not err and once.get(f"{svc} {op}"):
        err = once.pop(f"{svc} {op}")
    after = st.get("errors_after", {})  # "svc op" -> n: the first n calls succeed, later ones fail
    if not err and f"{svc} {op}" in after:
        if after[f"{svc} {op}"] > 0:
            after[f"{svc} {op}"] -= 1
        else:
            err = "InternalServerError"
    if err:
        print(f"An error occurred ({err})", file=sys.stderr)
        rc = 254
    elif (svc, op) == ("sts", "get-caller-identity"):
        out("arn:aws:iam::123456789012:role/test")
    elif (svc, op) == ("fsx", "describe-file-systems"):
        out(st["deploy"])
    elif (svc, op) == ("fsx", "describe-volumes"):
        if st.get("fsx_describe_err"):
            print(f"An error occurred ({st['fsx_describe_err']})", file=sys.stderr); sys.exit(254)
        tagged = st.setdefault("protect_tagged", [])
        arn = "arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/"
        vols = [("fsvol-0aaaaaaaaaaaaaaa1", "app01_data", "vu-1"), ("fsvol-0aaaaaaaaaaaaaaa2", "app01_log", "vu-2"),
                ("fsvol-0aaaaaaaaaaaaaaa9", "other_data", "vu-9")] + [tuple(r) for r in st.get("restored", [])]
        # #222: the same volume name in another SVM of the file system
        other_svm = [("fsvol-0aaaaaaaaaaaaaaa8", "app01_data", "vu-8")] if st.get("other_svm_volume") else []
        vols = [v for v in vols if v[0] not in st.get("deleted_vols", [])]
        # #145: drill clones (ONTAP-made volumes FSx lists too). A torn-down clone stays listed as DELETING for
        # drill_lag more describes ("drill_gone_after": name -> describes left), then is gone.
        gone_after, deleting = st.setdefault("drill_gone_after", {}), set()
        for c in list(st.get("drill_clones", [])):
            if c[0] in st.get("deleted_vols", []):  # #253: deleted through FSx
                continue
            if c[1] in gone_after:
                if gone_after[c[1]] <= 0:
                    st["drill_clones"].remove(c)
                    continue
                gone_after[c[1]] -= 1
                if not st.get("drill_stale"):  # #253: a stale listing stays CREATED after the ONTAP delete
                    deleting.add(c[0])
            vols.append(tuple(c[:3]))
        root = [("fsvol-0aaaaaaaaaaaaaa00", "svm_cfg_root", "vu-0")] if st.get("with_root") else []
        out({"Volumes": [{"VolumeId": i, "Name": n, "ResourceARN": arn + i,
                          "FileSystemId": st.get("vol_fs", {}).get(i, "fs-0aaaaaaaaaaaaaaaa"),
                          "Lifecycle": "DELETING" if i in deleting else "CREATED",
                          "OntapConfiguration": {"UUID": u, "StorageVirtualMachineId": svm,
                                                 "StorageVirtualMachineRoot": n.endswith("_root")},
                          "Tags": [{"Key": "drs-fsxn:protect", "Value": "true"}] if i in tagged else []}
                         for vs, svm in ((vols + root, "svm-0aaaaaaaaaaaaaaaa"), (other_svm, "svm-0bbbbbbbbbbbbbbbb"))
                         for i, n, u in vs]})
    elif (svc, op) == ("fsx", "describe-storage-virtual-machines"):
        out({"StorageVirtualMachines": st.get("svms", [
            {"StorageVirtualMachineId": "svm-0aaaaaaaaaaaaaaaa", "Name": "svm_cfg", "FileSystemId": "fs-0aaaaaaaaaaaaaaaa"},
            {"StorageVirtualMachineId": "svm-0bbbbbbbbbbbbbbbb", "Name": "svm_other", "FileSystemId": "fs-0aaaaaaaaaaaaaaaa"}])})
    elif (svc, op) == ("fsx", "delete-volume"):
        st.setdefault("deleted_vols", []).append(opt(a, "--volume-id"))
        out({"VolumeId": opt(a, "--volume-id"), "Lifecycle": "DELETING"})
    elif (svc, op) == ("backup", "list-recovery-points-by-backup-vault"):
        vol = "arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/fsvol-0aaaaaaaaaaaaaaa"
        rp = "arn:aws:backup:us-east-1:123456789012:recovery-point:"
        rps = st.get("recovery_points", [
            {"RecoveryPointArn": rp + "rp-old", "Status": "COMPLETED", "ResourceArn": vol + "1",
             "BackupVaultName": "lab-vault", "CreationDate": "2026-12-08T00:00:00Z"},
            {"RecoveryPointArn": rp + "rp-new", "Status": "COMPLETED", "ResourceArn": vol + "1",
             "BackupVaultName": "lab-vault", "CreationDate": "2026-12-08T06:00:00Z"},
            {"RecoveryPointArn": rp + "rp-other", "Status": "COMPLETED", "ResourceArn": vol + "1",
             "BackupVaultName": "someone-elses", "CreationDate": "2026-12-08T09:00:00Z"},
            {"RecoveryPointArn": rp + "rp-running", "Status": "RUNNING", "ResourceArn": vol + "1",
             "BackupVaultName": "lab-vault", "CreationDate": "2026-12-08T08:00:00Z"},
            # #222: a newer point of another volume in the same vault; the --by-resource-arn filter must drop it
            {"RecoveryPointArn": rp + "rp-othervol", "Status": "COMPLETED", "ResourceArn": vol + "2",
             "BackupVaultName": "lab-vault", "CreationDate": "2026-12-08T10:00:00Z"}])
        vault, res = opt(a, "--backup-vault-name"), opt(a, "--by-resource-arn")
        out({"RecoveryPoints": [r for r in rps if r["BackupVaultName"] == vault
                                and (res is None or r["ResourceArn"] == res)]})
    elif (svc, op) == ("backup", "get-recovery-point-restore-metadata"):
        # #197: the keys AWS Backup returns for an FSx for ONTAP volume (lab run 8)
        out({"RestoreMetadata": {"FileSystemId": "fs-0aaaaaaaaaaaaaaaa", "Lifecycle": "CREATED", "Name": "app01_data",
                                 "OntapConfiguration": json.dumps({"JunctionPath": "/app01_data", "SizeInMegabytes": 20480,
                                                                   "StorageVirtualMachineId": "svm-0aaaaaaaaaaaaaaaa"}),
                                 "VolumeId": "fsvol-0aaaaaaaaaaaaaaa1", "VolumeType": "ONTAP",
                                 "aws:backup:request-id": "req-fake-1"}})
    elif (svc, op) == ("backup", "start-restore-job"):
        meta = json.loads(opt(a, "--metadata"))
        unknown = sorted(set(meta) - {"Name", "OntapConfiguration", "aws:backup:request-id"})
        if unknown:  # #197: what start-restore-job answered in the lab
            print("An error occurred (InvalidParameterValueException) when calling the StartRestoreJob operation: "
                  f"Invalid restore metadata. Restore Metadata has unknown keys {','.join(unknown)}", file=sys.stderr)
            sys.exit(254)
        st["restore_meta"] = meta
        st["restored"] = [["fsvol-0bbbbbbbbbbbbbbb1", st.get("restored_name") or meta["Name"], "vu-rt"]]
        out({"RestoreJobId": "rj-1"})
    elif (svc, op) == ("backup", "describe-restore-job"):
        status = st.get("restore_status", "COMPLETED")
        out({"RestoreJobId": "rj-1", "Status": status,
             **({"CreatedResourceArn": "arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/fsvol-0bbbbbbbbbbbbbbb1"}
                if status == "COMPLETED" else {})})
    elif (svc, op) == ("fsx", "tag-resource"):
        st.setdefault("protect_tagged", []).append(opt(a, "--resource-arn").rsplit("/", 1)[-1])
        out({})
    elif (svc, op) == ("ssm", "describe-instance-information"):
        out("Online")
    elif (svc, op) == ("ssm", "send-command"):
        text = " ".join(json.loads(opt(a, "--parameters")).get("commands", [])) or f"document:{opt(a, '--document-name')}"
        st["cmds"].append(text)
        if "AwsReplicationWindowsInstaller" in text:
            st["agent"] = True
        out(f"cmd-{len(st['cmds'])}")
    elif (svc, op) == ("ssm", "get-command-invocation"):
        text = st["cmds"][int(opt(a, "--command-id").split("-")[1]) - 1]
        if q == "Status":
            out("Success")
        elif text.endswith("SourceBootLogin"):
            out(json.dumps(st.get("bootlogin", {"instanceId": "i-0123456789abcdef0", "targets": ["10.0.1.10", "10.0.2.10"],
                                                  "sessionsPerTarget": 2, "removedPersistent": 4, "persistentLeft": 0,
                                                  "taskRegistered": True, "connections": 4})))
        elif "LastBootUpTime" in text:  # #328: boot_time; reboot-instances moves it on unless "boot_stuck"
            out(f"2026-01-01T00:{st.get('boots', 0):02d}:00.0000000+00:00")
        elif "Multipath-IO" in text and st.get("mpio_states"):  # lab-bootstrap: one state per check, the last stays
            out(st["mpio_states"].pop(0) if len(st["mpio_states"]) > 1 else st["mpio_states"][0])
        elif "# preflight guest facts" in text:  # #328: one command for the four guest facts
            facts = {"mpio": "claimed", "iqn": IQN, "hostname": HOST, "sessions": st.get("sessions", "2,2")}
            facts.update(st.get("guest_facts", {}))  # a test can change or drop (null) a fact
            out(json.dumps({k: v for k, v in facts.items() if v is not None}))
        elif "# preflight LIF reachability" in text:
            n = len(re.findall(r"'\d+\.\d+\.\d+\.\d+'", text))
            out(json.dumps([st.get("lif_reachable", True)] * n))
        elif "Multipath-IO" in text:
            out("claimed")
        elif "Get-InitiatorPort" in text:
            out(IQN)
        elif "COMPUTERNAME" in text:
            out(HOST)
        elif "Get-IscsiConnection" in text:
            out(st.get("sessions", "2,2"))
        elif "Test-NetConnection" in text:
            out("True")
        else:
            out("")
    elif (svc, op) == ("ec2", "reboot-instances"):
        if not st.get("boot_stuck"):
            st["boots"] = st.get("boots", 0) + 1
        st.setdefault("reboots", []).append(opt(a, "--instance-ids"))
        out("")
    elif (svc, op) == ("ssm", "get-parameter") and (opt(a, "--name") or "").endswith("/backends"):
        # #125: the backend registry parameter; absent (single form) unless the state sets "registry"
        if st.get("registry_error"):
            print(st["registry_error"], file=sys.stderr)
            rc = 254
        elif st.get("registry") is None:
            print("An error occurred (ParameterNotFound) when calling the GetParameter operation", file=sys.stderr)
            rc = 254
        else:
            out(json.dumps(st["registry"]))
    elif (svc, op) == ("ssm", "get-parameter"):
        if st["record"] is None:
            print("An error occurred (ParameterNotFound)", file=sys.stderr)
            rc = 254
        else:
            out(json.dumps(st["record"]))
    elif (svc, op) == ("drs", "describe-source-servers") and "--filters" not in a:
        # the CLI requires --filters here; every caller must pass it (an empty '{}' is fine)
        print("aws: error: the following arguments are required: --filters", file=sys.stderr)
        rc = 252
    elif (svc, op) == ("drs", "describe-source-servers"):
        servers = [{"sourceServerID": SID,
                    "sourceProperties": {"identificationHints": {"hostname": HOST.lower() + ".example.com",
                                                                 "awsInstanceID": st.get("server_iid", INST)},
                                         "disks": [{"deviceName": "\\\\?\\PhysicalDrive0", "bytes": 1}]},
                    "dataReplicationInfo": {"dataReplicationState": "DISCONNECTED" if st.get("server_disconnected") else "CONTINUOUS",
                                            "replicatedDisks": [{"deviceName": "\\\\?\\PhysicalDrive0"}]}}
                   ] if st["agent"] else []
        servers += [{"sourceServerID": x[0],
                     "sourceProperties": {"identificationHints": {"hostname": "app02.example.com", "awsInstanceID": x[1]},
                                          "disks": [{"deviceName": "\\\\?\\PhysicalDrive0", "bytes": 1}]},
                     "dataReplicationInfo": {"dataReplicationState": "CONTINUOUS",
                                             "replicatedDisks": [{"deviceName": "\\\\?\\PhysicalDrive0"}]}}
                    for x in st.get("extra_servers", [])]
        if q == "items[].sourceServerID":
            out("\t".join([x["sourceServerID"] for x in servers] + st.get("live_sids", [])))
        elif q == "length(items)":
            out(str(len(servers) + st.get("other_servers", 0)))
        elif q == "items[0].dataReplicationInfo.dataReplicationState":
            out(servers[0]["dataReplicationInfo"]["dataReplicationState"] if servers else "None")
        elif q:
            out("")
        else:
            out({"items": servers})
    elif (svc, op) == ("drs", "describe-recovery-instances"):
        ris = st.get("recovery_instances", [])
        if q == "length(items)":
            out(str(len(ris)))
        elif q and "ec2InstanceID" in q:  # lab run 12: drs-test.sh asks for a live instance of a real recovery
            out(st.get("live_recovery", ""))
        elif q and "isDrill" in q:  # #321: drs-test.sh terminate asks whether it is a drill; "ri_drill": false = recovery
            out(f"{'True' if st.get('ri_drill', True) else 'False'}\ts-0bbbbbbbbbbbbbbbb")
        elif opt(a, "--output") == "json":
            out(ris)
        else:
            out(" ".join(ris) if ris else "None")
    elif (svc, op) == ("drs", "describe-recovery-snapshots"):
        want = opt(a, "--source-server-id")
        extra = {x[0] for x in st.get("extra_servers", [])}
        if want in extra:
            out({"items": [{"sourceServerID": want, "ebsSnapshots": st.get("extra_recovery_snapshots", [])}]})
        elif not st["agent"]:
            print("An error occurred (ResourceNotFoundException) source server not found", file=sys.stderr)
            rc = 254
        else:
            out({"items": [{"sourceServerID": SID, "ebsSnapshots": st.get("recovery_snapshots", [])}]})
    elif (svc, op) == ("ec2", "delete-snapshot"):
        sid = opt(a, "--snapshot-id")
        if sid not in [x[0] for x in st.get("snapshots", [])]:
            print("An error occurred (InvalidSnapshot.NotFound) the snapshot does not exist", file=sys.stderr)
            rc = 254
        else:
            st["snapshots"] = [x for x in st["snapshots"] if x[0] != sid]
            out({})
    elif (svc, op) == ("drs", "terminate-recovery-instances"):
        st["recovery_instances"] = []
        out({})
    elif (svc, op) == ("drs", "disconnect-source-server"):
        st["server_disconnected"] = True
        out({})
    elif (svc, op) == ("drs", "delete-source-server"):
        sid = opt(a, "--source-server-id")
        if st.get("delete_conflicts", 0) > 0:
            # #126: a drill still launching: the server cannot be deleted, and its instance appears meanwhile
            st["delete_conflicts"] -= 1
            st["recovery_instances"] = st.get("late_instances", st.get("recovery_instances", []))
            print("An error occurred (ConflictException) when calling DeleteSourceServer: it must be disconnected first",
                  file=sys.stderr)
            rc = 254
        elif sid in {x[0] for x in st.get("extra_servers", [])}:
            st["extra_servers"] = [x for x in st["extra_servers"] if x[0] != sid]
        else:
            st["agent"] = False
        out({})
    elif (svc, op) == ("lambda", "get-function"):
        if st.get("no_lambda"):
            print("An error occurred (ResourceNotFoundException)", file=sys.stderr)
            rc = 254
        else:
            out("drs-fsxn-orchestrator")
    elif (svc, op) == ("ssm", "list-associations"):
        out("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    elif (svc, op) == ("ssm", "start-associations-once"):
        out({})
    elif (svc, op) == ("ssm", "get-parameters-by-path"):
        sub = opt(a, "--path").rsplit("/", 1)[1]
        names = st.get("params", {}).get(sub, [])
        if opt(a, "--output") == "json":
            out(names)  # #285: the CLI applies --query to all pages together
        else:  # text: --query runs per page of 10, one line per page (what lab-down used to read with read -a)
            out("\n".join(" ".join(names[i:i + 10]) for i in range(0, len(names), 10)) or "None")
    elif (svc, op) == ("ssm", "put-parameter"):
        st.setdefault("puts", []).append({"name": opt(a, "--name"), "value": opt(a, "--value")})
        out({"Version": len(st["puts"])})
    elif (svc, op) == ("ssm", "delete-parameters"):
        names = a[a.index("--names") + 1:]
        for k in st.get("params", {}):
            st["params"][k] = [n for n in st["params"][k] if n not in names]
        out({})
    elif (svc, op) == ("ec2", "describe-security-groups"):
        out(st.get("sgs", []))
    elif (svc, op) == ("ec2", "delete-security-group") and st.get("sg_block", 0) > 0:
        st["sg_block"] -= 1
        print("An error occurred (DependencyViolation) resource sg has a dependent object", file=sys.stderr)
        rc = 254
    elif (svc, op) == ("ec2", "delete-security-group"):
        st["sgs"] = [g for g in st.get("sgs", []) if g[0] != opt(a, "--group-id")]
        out({})
    elif (svc, op) == ("ec2", "delete-volume"):
        vid = opt(a, "--volume-id")
        if vid not in [x[0] for x in st.get("volumes", [])]:
            print("An error occurred (InvalidVolume.NotFound) the volume does not exist", file=sys.stderr)
            rc = 254
        else:
            st["volumes"] = [x for x in st["volumes"] if x[0] != vid]
            out({})
    elif (svc, op) == ("ec2", "describe-volumes") and "tag:drs-fsxn:deployment" in " ".join(a):
        out(" ".join(st.get("tagged_volumes", [])))  # #112: the deployment's unattached DRS volumes
    elif (svc, op) == ("ec2", "describe-snapshots") and "tag:drs-fsxn:deployment" in " ".join(a):
        out("\n".join("\t".join(x) for x in st.get("tagged_snapshots", [])))  # #112: [snapshot, source server]
    elif (svc, op) == ("ec2", "describe-volumes"):
        rows = st.get("volumes", [])
        out(" ".join(v[0] for v in rows if v[2] == "available") if q == "Volumes[].VolumeId"
            else "\n".join("\t".join(map(str, v)) for v in rows))
    elif (svc, op) == ("ec2", "describe-snapshots"):
        rows = st.get("snapshots", [])
        out(" ".join(v[0] for v in rows) if q == "Snapshots[].SnapshotId" else "\n".join("\t".join(map(str, v)) for v in rows))
    elif (svc, op) == ("drs", "describe-replication-configuration-templates"):
        out({"items": [{"replicationConfigurationTemplateID": "rct-0"}]})
    elif (svc, op) == ("iam", "get-instance-profile"):
        out("1")
    elif (svc, op) == ("drs", "get-replication-configuration"):
        out({**st["repl"], "sourceServerID": SID})
    elif (svc, op) == ("drs", "update-replication-configuration"):
        r = st["repl"]
        if "--staging-area-tags" in a:
            r["stagingAreaTags"] = json.loads(opt(a, "--staging-area-tags", "{}"))
        r["stagingAreaSubnetId"] = opt(a, "--staging-area-subnet-id", r["stagingAreaSubnetId"])
        r["dataPlaneRouting"] = opt(a, "--data-plane-routing", r["dataPlaneRouting"])
        if "--no-create-public-ip" in a:
            r["createPublicIP"] = False
        if "--no-auto-replicate-new-disks" in a:
            r["autoReplicateNewDisks"] = False
        elif "--auto-replicate-new-disks" in a:
            r["autoReplicateNewDisks"] = True
        out({"stagingAreaSubnetId": r["stagingAreaSubnetId"], "dataPlaneRouting": r["dataPlaneRouting"]})
    elif (svc, op) == ("drs", "get-launch-configuration"):
        out(LT if q == "ec2LaunchTemplateID" else {**st["launch_cfg"], "ec2LaunchTemplateID": LT,
                                                   "sourceServerID": SID})
    elif (svc, op) == ("drs", "update-launch-configuration"):
        c = st["launch_cfg"]
        for flag, key, val in (("--no-copy-private-ip", "copyPrivateIp", False), ("--copy-tags", "copyTags", True),
                               ("--post-launch-enabled", "postLaunchEnabled", True)):
            if flag in a:
                c[key] = val
        c["launchDisposition"] = opt(a, "--launch-disposition", c.get("launchDisposition"))
        c["targetInstanceTypeRightSizingMethod"] = opt(a, "--target-instance-type-right-sizing-method",
                                                       c.get("targetInstanceTypeRightSizingMethod"))
        out(c)
    elif (svc, op) == ("ec2", "describe-tags"):
        # #317: drs-fsxn:deployment is kept apart from drs-fsxn:host ("tag")
        deploy = any("Values=drs-fsxn:deployment" in x for x in a)
        out((st.get("deploy_tag") if deploy else st.get("tag")) or "None")
    elif (svc, op) == ("ec2", "create-tags"):
        tags = opt(a, "--tags")
        st["deploy_tag" if "Key=drs-fsxn:deployment," in tags else "tag"] = tags.split("Value=", 1)[1]
        out({})
    elif (svc, op) == ("ec2", "describe-instances") and "State.Name" in (q or ""):
        state = st.get("instance_states", {}).get(opt(a, "--instance-ids"), "terminated")
        if state == "not-found":
            print("An error occurred (InvalidInstanceID.NotFound) The instance ID does not exist", file=sys.stderr)
            rc = 254
        else:
            out(state)
    elif (svc, op) == ("ec2", "terminate-instances"):  # #376: the instance is gone from now on
        st.setdefault("instance_states", {})[opt(a, "--instance-ids")] = "terminated"
        out({})
    elif (svc, op) == ("ec2", "describe-instances"):
        out("t3.large")
    elif (svc, op) == ("ec2", "describe-launch-template-versions"):
        data = st["lt_data"]
        out(data if q == "LaunchTemplateVersions[0].LaunchTemplateData"
            else {"LaunchTemplateVersions": [{"VersionNumber": st["lt_version"], "LaunchTemplateData": data}]})
    elif (svc, op) == ("ec2", "create-launch-template-version"):
        st["lt_version"] += 1
        st["lt_pending"] = {**st["lt_data"], **json.loads(opt(a, "--launch-template-data"))}
        out(str(st["lt_version"]))
    elif (svc, op) == ("ec2", "modify-launch-template"):
        st["lt_data"] = st.pop("lt_pending")
        out({})
    elif (svc, op) == ("drs", "list-launch-actions"):
        out(st["actions"] if q else {"items": st["actions"]})
    elif (svc, op) == ("drs", "put-launch-action"):
        act = {"actionId": opt(a, "--action-id"), "actionCode": opt(a, "--action-code"),
               "actionVersion": opt(a, "--action-version"), "active": "--active" in a,
               "optional": "--optional" in a, "order": int(opt(a, "--order")), "category": opt(a, "--category"),
               "name": opt(a, "--name"), "type": "SSM_COMMAND", "parameters": {}}
        st["actions"] = [x for x in st["actions"] if x["actionId"] != act["actionId"]] + [act]
        out(act)
    elif (svc, op) == ("drs", "start-recovery"):
        out("drsjob-0")
    elif (svc, op) == ("drs", "describe-jobs"):
        # #282: "job_status", "launch_status", "runs" and "launch_instance" let a test make the launch fail
        if not q:
            # #126: lab-down.sh lists every job; "jobs" stay as given until they have been listed "job_polls" times
            jobs = st.get("jobs", [])
            if "job_polls" in st:
                if st["job_polls"] <= 0:
                    jobs = [dict(j, status="COMPLETED") for j in jobs]
                st["job_polls"] -= 1
            out({"items": jobs})
        elif q == "items[0].status":
            out(st.get("job_status", "COMPLETED"))
        elif q.endswith(".launchStatus"):
            out(st.get("launch_status", "LAUNCHED"))
        else:
            out(st.get("runs", [{"action": "FSxN attach LUNs", "status": "SUCCEEDED"}]))
    elif (svc, op) == ("drs", "describe-job-log-items"):
        out(st.get("launch_instance", "i-0bbbbbbbbbbbbbbbb"))
    elif (svc, op) == ("ssm", "describe-automation-executions"):
        # lab run 12: "attach_execs" = [{"id", "instance", "status"}], newest first (drs-test.sh attach_result)
        out("\t".join(e["id"] for e in st.get("attach_execs", [])))
    elif (svc, op) == ("ssm", "get-automation-execution"):
        ex = next((e for e in st.get("attach_execs", []) if e["id"] == opt(a, "--automation-execution-id")), None)
        if ex is None:
            print("An error occurred (AutomationExecutionNotFoundException)", file=sys.stderr)
            rc = 255
        else:
            out(ex["instance"] if "InstanceId" in (q or "") else ex["status"])
    elif (svc, op) == ("lambda", "invoke"):
        p = json.loads(opt(a, "--payload"))
        act = p.get("action")
        paths = [q["path"] for q in p.get("requests", [])] or [p.get("path", "")]
        failing = [x for x in st.get("ontap_fail", []) for q in paths if act == "ontap_get" and x in q]
        if act == "ontap_get" and st.get("clone_query_fails") and any(  # #253
                str((q.get("params") or {}).get("name", "")).startswith("drl_") for q in p.get("requests", [])):
            failing = ["clone query"]
        if failing:
            r = {"errorMessage": "ONTAP GET failed: simulated"}
        elif act == "ontap_get" and "requests" in p:
            r = [ontap_body(st, q["path"], q.get("params", {})) for q in p["requests"]]
        elif act == "ontap_get":
            r = ontap_body(st, p["path"], p["params"])
        elif act == "preflight_facts":
            # The real shaping code runs against a fake read-only ONTAP client; every GET it makes is
            # logged to "$FAKE_AWS_LOG.ontap" so tests can assert on the query shapes.
            r = preflight_facts(st, p)
        elif act == "register_source":
            rec = dict(st["record"] or {})
            merged = {**rec, **(p.get("settings") or {}), "hostname": p["hostname"].split(".")[0].upper(),
                      "iqn": p["iqn"], "instanceId": p["instanceId"]}
            merged = {k: v for k, v in merged.items() if k not in (p.get("drop") or [])}  # #252
            st["record"] = merged
            r = {"host": merged}
        elif act == "ensure_ladder" and st.get("ladder_error"):
            r = {"errorMessage": st["ladder_error"], "errorType": "ValueError"}
            failing = ["ensure_ladder"]
        elif act == "ensure_ladder":
            r = {"host": p["hostname"].upper(), "volumes": sorted({f"app01_{v}" for v in st.get("lun_vols", ["data"])}),
                 "policy": "drsfsxn_ladder", "target": "volume", "firstSnapshot": None}
        elif act == "lab_release_ladder" and st.get("release_fails"):
            r = {"errorMessage": "lab actions are disabled", "errorType": "ValueError"}
            failing = ["lab_release_ladder"]
        elif act == "lab_release_ladder":
            r = {"released": ["cg:cg_app01"]}
        elif act == "restore_luns" and st.get("restore_error"):
            r = {"errorMessage": st["restore_error"], "errorType": "FailClosed"}
            failing = ["restore_luns"]
        elif act == "restore_luns":
            dry = p.get("dryRun") is True
            r = {"host": p["hostname"], "instanceId": "i-0123456789abcdef0", "snapshot": p.get("snapshot") or "drsfsxn_hourly.v",
                 "luns": ["/vol/app01_data/lun0"], "volumes": ["app01_data"], "dryRun": dry,
                 "preRestoreSnapshot": None if dry else "pre_restore_1765190000", "seconds": 0.0 if dry else 4.2}
        elif act == "teardown" and p["instanceId"] in st.get("teardown_fails", []):
            r = {"errorMessage": "ONTAP unreachable", "errorType": "OntapError"}
            failing = ["teardown"]
        elif act == "teardown":
            # #145: the drill's clones (drl_<instance hex>_*) go away; a "drill_held" instance keeps them (#201)
            tag = "drl_" + p["instanceId"][2:]
            mine = [c[1] for c in st.get("drill_clones", []) if c[1].startswith(tag + "_")]
            held_iid = p["instanceId"] in st.get("drill_held", [])
            held_be = st.get("held_backends")  # #125: only clones on these backends are held (default: every one)

            def one(names, backend=None):
                held = held_iid and (held_be is None or backend in held_be)
                if held:
                    return {"removed": [], "held": {n: "a locked snapshot" for n in names}}
                for n in names:
                    st.setdefault("drill_gone_after", {}).setdefault(n, st.get("drill_lag", 0))
                return {"removed": [f"volume:{n}" for n in names]}
            if st.get("multi_backend"):
                # #125: a Lambda with several backends answers per backend (Router.teardown)
                where = st.get("clone_backend", {})
                names = sorted({"default", "secondary"} | set(where.values()))
                r = {"instanceId": p["instanceId"],
                     "backends": {b: one([n for n in mine if where.get(n, "default") == b], b) for b in names}}
            else:
                r = {"instanceId": p["instanceId"], **one(mine)}
        elif act == "lab_cleanup" and st.get("lab_cleanup_error"):  # #328: lab-down step c judges by exit status
            r, failing = {"errorMessage": st["lab_cleanup_error"], "errorType": "OntapError"}, ["lab_cleanup"]
        elif act == "lab_cleanup":
            r = {"deleted": p["consistencyGroup"]}
        else:
            r = {}
        with open(a[-1], "w") as f:
            json.dump(r, f)
        meta = {"StatusCode": 200, "FunctionError": "Unhandled"} if failing else {"StatusCode": 200}
        # #281: without --output the CLI uses the profile's format; "default_output" stands in for the profile
        if (opt(a, "--output") or st.get("default_output", "json")) == "text":
            out("\t".join(str(v) for v in meta.values()))
        else:
            out(meta)
    elif (svc, op) == ("backup", "list-backup-jobs"):
        state = opt(a, "--by-state")
        if "backup_job_lists" in st:  # #253: the running jobs end after this many lists
            if st["backup_job_lists"] <= 0:
                for j in st.get("backup_jobs", []):
                    j["State"] = "COMPLETED"
            st["backup_job_lists"] -= 1
        out({"BackupJobs": [j for j in st.get("backup_jobs", []) if state is None or j["State"] == state]})
    elif (svc, op) == ("events", "disable-rule"):
        if st.get("no_rule"):
            print("An error occurred (ResourceNotFoundException) when calling the DisableRule operation", file=sys.stderr)
            rc = 254
        else:
            st.setdefault("disabled_rules", []).append(opt(a, "--name"))
    else:
        print(f"fake aws: unhandled call: {' '.join(argv)}", file=sys.stderr)
        # #328: also recorded, so a test can assert none happened (scripts often hide the exit code with || true)
        with open(os.environ["FAKE_AWS_LOG"] + ".unhandled", "a") as f:
            f.write(" ".join(argv) + "\n")
        rc = 99

    with open(path, "w") as f:
        json.dump(st, f)
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
