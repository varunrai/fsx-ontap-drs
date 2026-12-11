# Workflow: from `terraform apply` to an attached LUN

What Terraform deploys, what each script does, and what happens when DRS launches an instance. It covers both
entry paths, the [lab](./lab-guide.md) and [onboarding an existing server](./onboarding.md), which share one
Terraform module and one `onboard.sh`. The design rationale is in [architecture.md](./architecture.md) and the
control layers are in [safety-model.md](./safety-model.md). IDs such as [L-17](validation/evidence.md#l-17) point into
the lab evidence in [validation/evidence.md](./validation/evidence.md).

| Layer | What it is |
|---|---|
| Infrastructure | Terraform deploys [modules/orchestrator](../modules/orchestrator). `examples/lab` also builds the VPC, FSxN and a Windows source around it. `examples/existing` wires the module to yours. |
| Operator scripts | Bash on your machine, using the AWS CLI and SSM Run Command. They read their targets from `terraform output` in `TF_DIR`. Every step reads state first, so a rerun changes nothing that is already right. |
| Runtime | As soon as a DRS launch is running, EventBridge and the Lambda start `EarlyTrigger`, which runs the trigger once the SSM agent is online; DRS's own post-launch action (about 6 minutes later) is the fallback. The trigger starts an SSM Automation, which calls the orchestrator Lambda and guest PowerShell. EventBridge also cleans up when an instance terminates, and once a day. |

## 1. What Terraform deploys

Both examples call the same module. The difference is who owns the VPC, the file system, the source server and the
ONTAP secret: the lab creates them, and an existing deployment passes them in as variables.

```mermaid
flowchart TB
  subgraph REG["AWS Region"]
    DRS["AWS DRS<br/>replication template"]
    SSM["SSM documents<br/>PostLaunchTrigger, AttachLuns, GuestAttach"]
    PS["Parameter Store<br/>prefix/host and prefix/disks"]
    SEC["Secrets Manager<br/>ONTAP credentials"]
    EB["EventBridge<br/>terminated and daily sweep"]
    SNS["SNS alerts"]
    subgraph VPC["VPC (lab: created, existing: yours)"]
      subgraph AZA["AZ-A production subnet"]
        SRC["Windows source EC2<br/>C: on EBS, D: and E: iSCSI LUNs"]
      end
      subgraph AZB["AZ-B DR subnet"]
        STG["DRS staging<br/>replication server and EBS"]
        LAM["Orchestrator Lambda"]
        REC["Drill or recovery EC2<br/>launched by DRS, isolated SG"]
      end
      subgraph FSX["FSx for ONTAP, Multi-AZ"]
        N1["node-1, AZ-A<br/>production LUNs and igroup"]
        N2["node-2, AZ-B<br/>standby, serves LUNs after AZ-A loss"]
      end
    end
  end
  SRC -->|"C: block replication"| STG
  SRC -->|"iSCSI 3260, MPIO"| N1
  STG -->|"DRS launches"| REC
  REC -->|"iSCSI, only after IQN change"| N2
  LAM -->|"ONTAP REST 443"| FSX
  LAM --> PS
  LAM --> SNS
  LAM -.->|"reads"| SEC
  EB -->|"teardown, sweep"| LAM
  SSM -->|"prepare, open_network, verify_sessions, finalize"| LAM
  DRS -.->|"post-launch action"| SSM
```

The data LUNs are never copied. A DRS-launched instance in AZ-B reaches the same file system through node-2, and
only after the orchestrator has given it its own IQN and opened iSCSI in its security group.

### The module: `modules/orchestrator`

Deployed by both examples.

| File | Resources | Role |
|---|---|---|
| [lambda.tf](../modules/orchestrator/lambda.tf) | Orchestrator Lambda (540 s timeout, in the VPC) and two log groups | The control plane. It zips `src/orchestrator/drs_fsxn`, calls the ONTAP REST API, EC2, DRS, SSM and SNS, and reads its settings from environment variables. |
| [ssm.tf](../modules/orchestrator/ssm.tf) | `PostLaunchTrigger` (Command) | DRS runs this on the launched instance. Guard: it does nothing unless the instance is in the isolated security group ([post-launch-guard.ps1.tftpl](../modules/orchestrator/ssm/post-launch-guard.ps1.tftpl)). It clears inherited iSCSI logins and **reboots while isolated**, then starts `AttachLuns` and waits for it. Once per instance: the first run writes `C:\ProgramData\FsxnDr\trigger\<instance-id>.json` and owns the attach; a later run (DRS after the early trigger) only waits for that attach and returns its result ([post-launch-once.ps1](../modules/orchestrator/ssm/post-launch-once.ps1)). The marker records the owner's process; if that run was killed before it started the attach (an SSM agent update restarts the agent, [#200](https://github.com/varunrai/fsx-ontap-drs/issues/200)), a later run takes the claim over, once per instance, after the guard ([post-launch-claim.ps1](../modules/orchestrator/ssm/post-launch-claim.ps1)). The attach starts with the claim's `ClientToken`, and a takeover reuses it, so an attach the dead run already started is returned, never started twice; the taker also skips the reboot step. To retry an attach by hand after it failed, delete the marker and `<marker>.takeover` on the instance, then send `PostLaunchTrigger` again. |
| | `EarlyTrigger` (Automation, [#150](https://github.com/varunrai/fsx-ontap-drs/issues/150)) | Started by the Lambda for an isolated DRS launch that entered `running`. Waits for DRS to register the recovery instance and for its SSM agent, then runs `PostLaunchTrigger`. Any failure before that aborts quietly and DRS's post-launch action does the attach. Off with `enable_early_trigger = false`. |
| | `AttachLuns` (Automation, [template](../modules/orchestrator/ssm/attach-luns.automation.yaml.tftpl)) | The pipeline in section 4. On any failure it re-isolates the instance and fails the launch action. |
| | `GuestAttach` (Command) | Writes [FsxnDr.ps1](../src/guest/FsxnDr.ps1) to `C:\ProgramData\FsxnDr` and runs the phase it is given: `identity`, `login` or `attach`. |
| | `DiskReport` and an association every 30 minutes | Targets instances with the `drs-fsxn:host` tag and writes drive letters and sizes to `<prefix>/disks/<instance-id>`, for the status page. Read only. |
| | [unpack_prepare.py](../modules/orchestrator/ssm/unpack_prepare.py) | The `Unpack` step. Lambda steps are `aws:invokeLambdaFunction`, which returns Prepare's response as one string; this splits it into the mode, hostname and plan, and builds Finalize's payload with `json.dumps`. |
| | [ssm-client.ps1](../modules/orchestrator/ssm/ssm-client.ps1) | Used by `PostLaunchTrigger` to start and watch `AttachLuns` through the two AWS SDK assemblies inside the AWSPowerShell module, without importing the module (the import took 44 to 47 s, [L-41](./validation/evidence.md#l-41)). Falls back to the module if the SDK cannot be loaded. |
| [events.tf](../modules/orchestrator/events.tf) | EventBridge rules, SNS topic, error alarm | An EC2 `running` event triggers `early_trigger` (it starts `EarlyTrigger` only for an instance in the isolated security group with a DRS tag), an EC2 `terminated` event triggers `teardown`, a daily schedule triggers `sweep`, an hourly one `ladder_check` (#180). Fail-closed alerts go to SNS. |
| [security.tf](../modules/orchestrator/security.tf) | `dr-isolated`, `drill-iscsi` and Lambda security groups, plus ingress rules on your FSxN security group | Isolated: outbound HTTPS only, the launch default. Drill-iscsi: outbound 3260 to FSxN only. On FSxN: 3260 from the drill and recovery groups, 443 from the Lambda. |
| [iam.tf](../modules/orchestrator/iam.tf) | Roles for the Lambda, the Automation and recovery instances; an operator policy | The Lambda can stop only instances tagged `drs-fsxn:host` and tag only DRS-managed ones. The recovery profile lets an instance start `AttachLuns`. |
| [status_page.tf](../modules/orchestrator/status_page.tf) | Status Lambda and Function URL (off by default) | Optional hosted read-only status page with redacted data. Also tags the orchestrator function (`drs-fsxn:*`) so one status page can find and show several file systems. See [status-page.md](./status-page.md). |
| [outputs.tf](../modules/orchestrator/outputs.tf) | Function name, prefix, document names, security group ids, instance profile, DR subnet | The scripts read these through `terraform output`. |

### Lab additions: `examples/lab`

| File | Creates |
|---|---|
| [network.tf](../examples/lab/network.tf) | A VPC with two AZs, public and private subnets, and one NAT gateway in the DR AZ. Routes are separate `aws_route` resources so the routes FSxN injects survive ([L-3](validation/evidence.md#l-3)). |
| [fsxn.tf](../examples/lab/fsxn.tf) | A generated `fsxadmin` secret, Multi-AZ FSxN with `route_table_ids`, the SVM `svm_drs` and the lab volumes. |
| [source.tf](../examples/lab/source.tf) | A Windows Server 2022 source in AZ-A tagged `drs-fsxn:host`; optionally the DRS replication template. |
| [security.tf](../examples/lab/security.tf), [iam.tf](../examples/lab/iam.tf) | The FSxN and app-prod security groups; the source role (SSM, DRS agent, disk report). |
| [ssm.tf](../examples/lab/ssm.tf) | The `LabSetup` document with the steps `mpio`, `connect` and `labdisks`. |
| [main.tf](../examples/lab/main.tf) | Calls the module with `enable_lab_actions = true` and `ontap_verify_tls = false`. |

### Existing server: `examples/existing`

The module only. You pass in `vpc_id`, `lambda_subnet_ids`, `dr_subnet_id`, `recovery_security_group_ids`,
`fsxn_security_group_id`, `fsxn_management_ip`, `svm_name` and `ontap_secret_arn` (or, for several file systems,
`file_systems`: [architecture](./architecture.md#several-file-systems-backends-125)). It creates no network, file system,
source server or DRS template. The route tables of the Lambda subnets must be listed in the file system's
`RouteTableIds`, or the Lambda cannot reach the floating management IP ([G-07](validation/evidence.md#g-07)). Its outputs
use the same names as the lab's, so the scripts work unchanged with `TF_DIR=examples/existing`.

## 2. Onboarding: two entry paths, one `onboard.sh`

```mermaid
flowchart LR
  subgraph LAB["Lab path"]
    LU["lab-up.sh"] --> TA1["terraform apply<br/>examples/lab"] --> LB["lab-bootstrap.sh<br/>MPIO, LUNs, disks"]
  end
  subgraph EXI["Existing server"]
    TA2["terraform apply<br/>examples/existing"] --> PRE["Already in place on your side:<br/>Multi-AZ FSxN, MPIO, LUN maps,<br/>igroup, consistency group, secret"]
  end
  LB --> OB["onboard.sh"]
  PRE --> OB
  OB --> S1["1. preflight.sh"] --> S2["2. install-drs-agent.sh"] --> S3["3. tag and register_source"] --> S4["4. configure-drs.sh"]
  S4 -.->|"after replication is CONTINUOUS"| DR["drs-test.sh drill"]
```

The lab builds its prerequisites itself, then hands over to the same `onboard.sh` that an existing server uses. Each
step reads the current state and writes only what differs.

1. **Preflight, [preflight.sh](../scripts/preflight.sh) (read only).** It collects facts and hands them as JSON to
   [src/onboarding/preflight.py](../src/onboarding/preflight.py), which prints `PASS`, `WARN` or `FAIL` per check.
   - From AWS: the FSx deployment type, the SSM ping status, the DRS replication state.
   - From the guest over SSM: MPIO claim, initiator IQN, computer name, iSCSI sessions per LIF, TCP 3260 to each LIF.
   - From ONTAP: the Lambda's `preflight_facts` action (GET requests only) returns the LUNs mapped to the IQN, the
     volumes, the consistency group and the LIFs.
   - It fails on: FSxN not Multi-AZ, MPIO not claiming iSCSI, no LUNs mapped, several volumes without a consistency
     group, an unreachable LIF, replication `STALLED` or `DISCONNECTED`. A fact it cannot read is only a warning.
2. **DRS agent, [install-drs-agent.sh](../scripts/install-drs-agent.sh).**
   - It looks up existing DRS source servers by instance id and hostname. It stops on an ambiguous hostname, and an
     existing server must replicate at most one disk.
   - It checks that DRS is initialised, has a replication template, and that the two DRS service instance profiles hold
     a role ([L-10](validation/evidence.md#l-10)).
   - It finds the boot disk (and refuses if it is iSCSI), then runs the installer with `--devices \\?\PhysicalDriveN`.
   - It applies per-server replication settings: staging in the DR subnet, private routing, no public IP.
3. **Fencing tag and host record.**
   - It sets `drs-fsxn:host=<HOST>`. The tag is what allows the Lambda to stop this instance as a fence, and it enrols
     the server in `DiskReport`.
   - With `--boot-login`, the `SourceBootLogin` document installs the startup-task login and removes the saved
     logins first ([onboarding](./onboarding.md#boot-login)); the record then gets `bootLogin: true`.
   - The Lambda's `register_source` action checks against ONTAP that the IQN maps LUNs, then writes
     `<prefix>/host/<HOST>`: the IQN, instance id, consistency group, volume-to-letter map, services,
     `allowFenceStop` and `snapshotSelection`.
   - The Lambda's `ensure_ladder` action sets the locked snapshot ladder (policy `drsfsxn_ladder` with snapshot
     locking, on the host's one volume; never a consistency group, [#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)) and takes a first locked snapshot; every lock stays within
     `lock_max_hours`. `onboard.sh` then tags the host's FSx volumes `drs-fsxn:protect=true`
     ([onboarding](./onboarding.md#ladder), [#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)).
4. **Launch settings, [configure-drs.sh](../scripts/configure-drs.sh).**
   - The DRS launch configuration: no private-IP copy, copy tags, started, no right-sizing, post-launch actions on.
   - A new default version of the EC2 launch template: the source's instance type, the DR subnet, **the isolated
     security group only**, the recovery instance profile, IMDSv2.
   - A DRS launch action that runs `PostLaunchTrigger` (order 2000, not optional).

`onboard.sh` then starts the `DiskReport` association once. With `--drill` it runs a first drill afterwards.

Throughout, `onboard.sh` writes a progress record to `<prefix>/onboarding/<HOST>` (the current step, the preflight
summary, and `done` or `failed` with the error at the end). The status page's **Onboarding & readiness** tab shows
it live and then keeps re-checking the host: agent, replication, fencing tag, host record, launch template, launch
configuration, post-launch action and last drill ([status-page.md](./status-page.md#onboarding-and-readiness)).

## 3. The lab: build a production-like source, then onboard it

### Bring it up: `lab-up.sh` (resumable)

1. `terraform init`.
2. `terraform apply` on `examples/lab`. FSxN creation takes about 45 minutes.
3. [lab-bootstrap.sh](../scripts/lab-bootstrap.sh) turns the empty source into a production-like iSCSI server:
   - It waits for SSM and for the computer rename.
   - MPIO runs in up to three passes with a reboot after each, until iSCSI is claimed (about 20 minutes).
   - The Lambda's `lab_setup` creates two LUNs in the volume `app01_data` (`lun0` 50 GB for D:, `lun1` 20 GB for E:)
     and the igroup `ig_app01`. There is no consistency group: the locked ladder needs one volume outside any
     consistency group ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)).
   - The `LabSetup` document logs in with two sessions per LIF and formats D: and E:.
   - It writes `drs-marker.txt` on D: and E:, which later proves what a drill sees. The host record comes later,
     from `onboard.sh` (section 2).
4. `onboard.sh`, the same path as section 2, for the primary source. With
   `additional_source_hostnames` the lab builds more sources; `lab-bootstrap.sh --host <HOST>` prepares each in
   parallel, and `lab-up.sh` prints the `onboard.sh` command for the others (`--onboard-all` onboards them too).

Then wait for DRS replication to reach `CONTINUOUS` (about 55 minutes for 35 GiB) before the first drill.

### Tear it down: `lab-down.sh --yes` (the order matters)

0. Check the snapshot locks on the lab volumes, through each orchestrator Lambda. A locked snapshot blocks deleting
   its volume and the file system, so while any lock is still running the script stops (exit 3) **before deleting
   anything** and prints when to rerun. `--wait-locks` waits instead, at most `lock_max_hours` (3 h in the lab). An
   unreadable lock or a failed check also stops it, unless `--ignore-lock-check`. No Lambda: the check is skipped
   with a note ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)). Before it waits or goes on, the
   lab-only action `lab_release_ladder` detaches the locked snapshot ladder, which would otherwise keep taking new
   locked snapshots; the snapshots that exist keep their locks and run out.
1. Terminate the DRS recovery instances of the lab source.
2. Collect the source's snapshot ids, because DRS cannot name them once the server is deleted.
3. Disconnect and delete the DRS source server, then remove the post-launch action id that `configure-drs.sh` saved
   for it (`scripts/.launch-action-id-<source-server-id>`).
4. Tear down the drills still in the SVM ([#145](https://github.com/varunrai/fsx-ontap-drs/issues/145)). The
   orchestrator removes a drill when its instance terminates, but asynchronously, and a drill clone left in the SVM
   makes `terraform destroy` fail on the SVM ("non-root volumes"). For each drill clone `drl_*` on the lab file
   systems whose instance is gone, the script invokes the orchestrator `teardown` on that file system's Lambda, then
   waits (`LAB_DOWN_POLLS` x `LAB_DOWN_SLEEP`) until FSx no longer lists the clones. A clone that is still there
   (its instance still runs, a snapshot lock holds it, or the teardown failed) is named, and step 8 does not run.
5. Run the Lambda's `lab_cleanup`. A consistency group would block deleting the volumes.
6. Delete the SSM parameters under `<prefix>/host`, `<prefix>/disks` and `<prefix>/onboarding`.
7. Delete the DRS replication and conversion security groups, polling while their network interfaces drain.
8. List the non-root volumes left in the lab file systems, then run `terraform destroy`, retried once after step 7.
   If the SVM delete is rejected for non-root volumes, the retry first waits for the drill clones again.
9. Delete the collected snapshots. Other DRS volumes and snapshots are listed, never deleted, unless you pass a
   `--purge-*` flag. Without `--yes` the script prints the plan and exits.

## 4. What happens when DRS launches an instance

> **The [L-17](validation/evidence.md#l-17) step.** The C: replica carries the source's persistent iSCSI logins. In the
> lab, a drill that reached the iSCSI network with them mounted the production LUNs and corrupted NTFS. The trigger
> therefore clears them and reboots while the instance is still isolated, before anything else runs. A source
> onboarded with `--boot-login` keeps no saved logins (a startup task logs in only on the source's own instance ID),
> so there is nothing to clear and no reboot ([L-38](validation/evidence.md#l-38)).

```mermaid
sequenceDiagram
  autonumber
  participant D as AWS DRS
  participant G as Guest (Windows)
  participant A as AttachLuns (SSM Automation)
  participant L as Orchestrator Lambda
  participant F as FSxN ONTAP
  D->>G: launch in the isolated SG
  Note over D,G: EarlyTrigger runs PostLaunchTrigger once SSM is online (#150); DRS runs it again ~6 min later and only waits
  Note over G: guard: must be in the isolated SG
  Note over G: clear inherited logins, reboot while isolated
  G->>A: start AttachLuns for this instance
  A->>L: prepare
  L->>F: drill: snapshot and FlexClones. recovery: fence, rotate IQN
  L-->>A: mode and plan
  A->>G: Identity phase, new unique IQN
  A->>L: open_network
  Note over L: drill: isolated plus drill-iscsi SG. recovery: production SG
  A->>G: Login phase
  G->>F: iSCSI login with the new IQN, MPIO check
  A->>L: verify_sessions
  L->>F: only the assigned IQN logged in?
  A->>G: Attach phase, disks online, letters, services
  A->>L: finalize, containment check, SNS
  A-->>G: success
  G-->>D: exit 0, launch action succeeded
  Note over A,L: any failure: NotifyFailure re-isolates a drill and alerts, FailExecution fails the action
```

Lambda steps are `aws:invokeLambdaFunction`, so a function error always fails the step ([L-40](./validation/evidence.md#l-40)
explains why not `aws:executeScript`). A failed Lambda step reports only that the function failed; the error itself is
in the orchestrator Lambda's CloudWatch log. If any step fails, the trigger exits non-zero and DRS marks the launch
action failed.

| Step | Runs as | What it does |
|---|---|---|
| WaitForSsmOnline | Automation | Waits for the instance's SSM ping status to be Online (up to 30 minutes). |
| Prepare | Lambda `prepare` | Decides drill or recovery from the DRS job and fails closed when unsure. Drill: snapshot, FlexClones, drill igroup. Recovery: fence the old source, rotate the IQN, update the host record. Returns the plan. |
| Unpack | Automation script | Splits Prepare's response into the mode, hostname and plan, and builds Finalize's payload. About 3.5 s. |
| GuestIdentity | GuestAttach `identity` | Waits for DRS's post-convert step to finish (at most 900 s; an OPTIMAL launch restarts once, so the step may run twice, [#244](https://github.com/varunrai/fsx-ontap-drs/issues/244)). Then sets a unique IQN, removes persistent targets and, for a drill, turns off DNS registration. |
| OpenNetwork | Lambda `open_network` | Drill: isolated plus drill-iscsi security groups. Recovery: the production security groups. |
| GuestLogin | GuestAttach `login` | Logins with the new IQN, two per LIF, and an MPIO check. Persistent, or without persistence when the host record has `bootLogin`; the attach then also points the startup task at the new instance, in a drill and a recovery, so the instance logs back in after a reboot ([#166](https://github.com/varunrai/fsx-ontap-drs/issues/166)). |
| VerifySessions | Lambda `verify_sessions` | Checks on ONTAP that only the assigned IQN is logged in from this instance. Otherwise it re-isolates the instance and fails. |
| GuestAttach | GuestAttach `attach` | Brings disks online, restores drive letters and restarts the listed services. |
| Finalize | Lambda `finalize` | Containment check and SNS notification. |

On termination, EventBridge calls `teardown`, which removes the instance's igroup, clones and snapshot and purges the
SVM recovery queue ([L-16](validation/evidence.md#l-16)). A daily `sweep` removes orphaned drills and alerts on expired
ones and on anything it could not clean up.

## 5. Drill vs recovery: what changes on ONTAP

A drill gets its own copy of the data and its own igroup. A recovery takes over the production igroup by swapping the
IQN in it, so the old server cannot log in again even if it comes back.

**Drill.** Production is untouched.

```mermaid
flowchart LR
  subgraph PROD["Production, unchanged"]
    SRC["Source EC2<br/>IQN host"] -->|"logged in"| IGP["igroup ig_app01<br/>production IQN only"] -->|"maps"| LUN["app01_data / lun0"]
  end
  subgraph DRILL["Drill, created by prepare"]
    DEC["Drill EC2<br/>IQN host-drill-id"] -->|"logs in"| IGD["igroup drl_id<br/>drill IQN only"] -->|"maps"| CLN["FlexClone drl_id_app01_data<br/>QoS drs_drill_qos"]
  end
  LUN -->|"snapshot and clone"| CLN
```

One volume gets a volume snapshot. Several volumes get a consistency-group snapshot; without a consistency group the
drill fails closed. Each clone carries the comment `drs-fsxn-drill ... expires=...` and is mapped with the production
LUN ids.

**Recovery.** Same LUN, new owner.

```mermaid
flowchart LR
  OLD["Old source EC2<br/>fenced, stopped if allowed"] -.->|"IQN removed"| IG["igroup ig_app01<br/>remove old IQN, add new IQN"]
  REC["Recovery EC2<br/>IQN host-id"] -->|"logs in"| IG
  IG -->|"maps"| LUN["app01_data / lun0<br/>same production LUN"]
```

Sessions from a stopped or terminated old source are ignored. Live sessions fail closed unless `allowFenceStop` is
true; then the Lambda requests a forced stop and rotates the IQN straight away, without waiting for the sessions to
clear ([L-37](validation/evidence.md#l-37)): the forced removal of the old IQN from the igroup is the fence. After the rotation the
Lambda shuts down the old IQN's sessions and looks again 5 seconds later; sessions that come back while the old
server is not stopping mean it is still running, which raises an SNS alert but does not stop the recovery. A partitioned but running source
keeps its sessions for about 12 minutes ([L-34](validation/evidence.md#l-34)); after that the IQN rotation alone fences it. The host record
then gets the new IQN and instance id, and `open_network` moves the instance to the production security group. Failback
is the same flow in the other direction ([lab guide](./lab-guide.md#failback)).

### Restoring LUNs from a locked restore point

Never automatic. A corrupted or encrypted LUN is restored by an operator while the host is stopped:
`scripts/restore-lun.sh --hostname H [--snapshot S] --yes` asks the Lambda for a plan (`restore_luns` with
`dryRun`), prints it, then runs it: the LUNs go offline, an unlocked `pre_restore_<epoch>` snapshot keeps the
damaged state (read back on every volume before anything is overwritten), and each LUN is restored in place with
single-file SnapRestore, which leaves every newer locked snapshot as it is, then brought online. A failure leaves the
LUNs not yet restored offline and names the kept snapshot. The host record
gets `lastRestore`, SNS reports the result, and the operator starts the host. The runbook, including a LUN that was
deleted, is in the [lab guide](./lab-guide.md#restore-a-lun-from-a-locked-snapshot).

## 6. Reference

### Scripts

| Script | Used in | Effect | Role |
|---|---|---|---|
| [common.sh](../scripts/common.sh) | all | library | Terraform output reader, Region resolution, `invoke_lambda`, `run_ps` and `run_doc` over SSM, reboot and wait, source-server lookups, replication settings. |
| [lab-up.sh](../scripts/lab-up.sh) | lab | creates | init, apply, bootstrap, onboard. |
| [lab-bootstrap.sh](../scripts/lab-bootstrap.sh) | lab | guest and ONTAP | MPIO, LUNs (one volume), igroup, iSCSI login, disks, marker files. |
| [preflight.sh](../scripts/preflight.sh) | both | read only | Collects facts; `onboarding.preflight` judges them. |
| [onboard.sh](../scripts/onboard.sh) | both | writes | Preflight, agent, tag and host record, configure-drs; writes the progress record the status page shows. |
| [install-drs-agent.sh](../scripts/install-drs-agent.sh) | both, failback | writes | Boot-disk-only agent install and per-server replication settings. |
| [configure-drs.sh](../scripts/configure-drs.sh) | both, failback | writes | Launch configuration, launch template, post-launch action. `LAUNCH_SUBNET_ID` points a failback at production. |
| [drs-test.sh](../scripts/drs-test.sh) | both | recovery changes production | `drill`, `recovery` (needs `CONFIRM=yes`), `inspect`, `verify`, `prod-check`, `terminate`, `settings`. |
| [lab-down.sh](../scripts/lab-down.sh) | lab | destroys | Ordered, guarded teardown; plan only without `--yes`. |
| [restore-lun.sh](../scripts/restore-lun.sh) | both | changes production LUNs | Restores a stopped host's LUNs in place from a snapshot (default `lastVerifiedGood`) after keeping the current state. `--dry-run` shows the plan; `--yes` restores; with neither it exits 2. |
| [backup-restore-test.sh](../scripts/backup-restore-test.sh) | both | creates and deletes a scratch volume | Restores the newest AWS Backup recovery point of a protected volume to `drsfsxn_rt_<epoch>`, compares its LUNs with production, deletes it, and records the result in SSM `<prefix>/backup/<volume>`. Needs `--yes`. |
| [check-no-ids.sh](../scripts/check-no-ids.sh) | CI | read only | Fails if real AWS identifiers appear in the repository. |

### Lambda actions by caller

| Caller | Actions |
|---|---|
| AttachLuns Automation | `prepare`, `open_network`, `verify_sessions`, `finalize` |
| EventBridge | `early_trigger` (EC2 running), `teardown` (EC2 terminated), `sweep` (daily), `ladder_check` (hourly) |
| Operator scripts | `register_source`, `preflight_facts`, `ensure_ladder`, `restore_luns`, `inspect`, `ontap_get` |
| Operator, by hand | `clear_anomaly` (`hostname`, `confirmHostname`, `reason`) after checking a host the anomaly alert named |
| Lab scripts only | `lab_setup`, `lab_cleanup`, `lab_release_ladder`; refused unless `ENABLE_LAB_ACTIONS=true` |

### Guest library: `src/guest/FsxnDr.ps1`

One PowerShell library, rewritten to `C:\ProgramData\FsxnDr` by every document that uses it.
- Post-launch: `Invoke-FsxnIdentity`, `Invoke-FsxnLogin`, `Invoke-FsxnAttach`.
- Lab: `Initialize-FsxnMpio`, `Connect-FsxnTarget`, `Initialize-FsxnLabDisk`.
- Status: `Publish-FsxnDiskReport`.
