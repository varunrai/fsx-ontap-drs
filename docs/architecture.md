# Architecture

How a drill and a real recovery work, and what runs where. The control layers and the mode rules have their own
page: [safety-model.md](./safety-model.md). IDs such as [G-04](validation/evidence.md#g-04) and [L-17](validation/evidence.md#l-17) point into the lab evidence in
[validation/evidence.md](./validation/evidence.md); open work is in the
[GitHub issues](https://github.com/varunrai/fsx-ontap-drs/issues). For what Terraform deploys and what each script
does, see [workflow.md](./workflow.md).

## Scope

| # | In scope |
|---|---|
| S1 | A Windows Server EC2 instance with C: on EBS (replicated by DRS) and every data disk an iSCSI LUN on FSxN |
| S2 | FSxN **Multi-AZ** in one Region; the DR target is **another AZ** of that Region |
| S3 | Native MPIO (MSDSM, ALUA) with two sessions to each of the two iSCSI LIFs (one per FSxN node) |
| S4 | DRS replicates **only the boot disk** (the agent's `--devices` is set to it, [G-04](validation/evidence.md#g-04)) and does not adopt disks attached later (`autoReplicateNewDisks` is off, [L-36](validation/evidence.md#l-36)) |
| S5 | N LUNs across M volumes per host (several volumes need an ONTAP consistency group); one host per IQN |

**Not covered:** application-consistent snapshots ([G-18](validation/evidence.md#g-18)), Region or FSxN-level failure ([G-20](validation/evidence.md#g-20)), WSFC and shared
igroups, Linux guests, on-premises servers.

**Scope decision ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180), 2026-12-08):** this is an AZ-loss tool.
The data LUNs stay on one Multi-AZ file system and a recovery attaches them where they are. The loss of a Region or of
the file system is out of scope; cross-Region DR (a second file system kept in step with SnapMirror) is planned as a
separate piece of work. Protection against a corrupted, encrypted or deleted LUN comes from locked ONTAP snapshots
on the production volumes (drills test them; `scripts/restore-lun.sh` restores from them in place) and an AWS Backup
copy outside the file system, which is still in progress under #180.

## Why it works

```
                 Region
 ┌────────────────────────────────────────────────────────────────┐
 │  AZ-A (prod)                      AZ-B (DR)                    │
 │  ┌──────────────┐                 ┌──────────────────────────┐ │
 │  │ EC2 (source) │                 │ DRS staging (EBS repl.)  │ │
 │  │  C: EBS ─────┼── DRS agent ───►│                          │ │
 │  │  D:,E:.. ────┼─┐               │ Recovery / Drill EC2     │ │
 │  └──────────────┘ │ iSCSI+MPIO    │  C: from DRS             │ │
 │                   │            ┌──┼─ D:,E:.. ◄── post-launch │ │
 │                   │            │  │              action      │ │
 │                   │            │  └──────────────────────────┘ │
 │                   │            │                               │
 │  ┌────────────────▼────────────▼────────────────┐              │
 │  │ FSxN Multi-AZ   node-1 (AZ-A)  node-2 (AZ-B) │              │
 │  │   prod vols/LUNs ──FlexClone──► drill clones │              │
 │  └──────────────────────────────────────────────┘              │
 └────────────────────────────────────────────────────────────────┘
```

- **Recovery:** the production LUNs are already reachable from AZ-B through the surviving FSxN node. Boot C: in
  AZ-B, fence the old host (IQN rotation) and log in to the same LUNs. No data is copied, and the data RPO is
  about zero because FSxN HA is synchronous.
- **Drill:** FlexClones are instant, space-efficient and writable. The drill instance gets clones of the same
  LUNs while production keeps running.

## Post-launch action

The **Command** document `<prefix>-PostLaunchTrigger` runs on the launched instance. DRS starts it about 6 minutes
after the instance is reachable ([L-39](validation/evidence.md#l-39)), so the module starts it earlier: when EC2 reports
an isolated DRS launch as `running`, the Lambda starts the `<prefix>-EarlyTrigger` Automation, which runs the trigger as
soon as the instance's SSM agent is online ([#150](https://github.com/varunrai/fsx-ontap-drs/issues/150)). The trigger
is once per instance: the first run owns the attach, and DRS's later run only waits for that attach and returns its
result. (The DRS `DYNAMIC` parameter for the instance id is rejected at run time, so the trigger reads its own id from
IMDS, [L-11](validation/evidence.md#l-11).) The trigger:

1. refuses to run, changing nothing, unless the instance is in the isolated security group;
2. removes persistent iSCSI logins inherited from the source and **reboots while isolated** (`exit 3010`; SSM
   re-runs the trigger after the reboot). This step is mandatory ([L-17](validation/evidence.md#l-17));
3. starts the Automation `<prefix>-AttachLuns` for itself and waits (through the AWS SDK, without importing
   AWSPowerShell; [L-41](validation/evidence.md#l-41)). It exits non-zero unless the Automation
   succeeded, which is how DRS marks the launch action succeeded or failed.

```
WaitForSsmOnline
Prepare        Lambda prepare         mode and plan; drill: clones, recovery: fence and IQN rotation
Unpack         script                 splits Prepare's response into mode, hostname, plan
BranchOnMode   noop -> Finalize
GuestIdentity  guest, Phase=identity  unique IQN, no persistent targets, drill: DNS registration off
OpenNetwork    Lambda open_network    drill: isolated + drill-iSCSI SG; recovery: production SG
GuestLogin     guest, Phase=login     persistent logins with the new IQN, MPIO check
VerifySessions Lambda verify_sessions only the assigned IQN logged in, else re-isolate and fail
GuestAttach    guest, Phase=attach    disks online, letters restored, services restarted
Finalize       Lambda finalize        containment check and SNS notification
on failure     NotifyFailure (re-isolates drills) -> FailExecution (DRS marks the action failed)
```

Lambda steps are `aws:invokeLambdaFunction` steps, so a function error always fails the step. Prepare's response
comes back as one string; a short `Unpack` step ([unpack_prepare.py](../modules/orchestrator/ssm/unpack_prepare.py))
splits it into the mode, hostname and plan and builds Finalize's payload. Not `aws:executeScript`: SSM reports that
step done only at fixed check points (3.5 s, 12.7 s, 39.9 s, then every 27 s), which turned a 14 s Prepare into 40 s
([#162](https://github.com/varunrai/fsx-ontap-drs/issues/162), [L-40](./validation/evidence.md#l-40)).

### Drill (`prepare`)

1. The host record gives the production LUNs: the LUN maps of the igroups that contain the host IQN.
2. Snapshot, by the host record's `snapshotSelection` ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)):
   - `newestLocked` (default): the newest **locked** ladder snapshot that every volume has
     ([onboarding](./onboarding.md#ladder)). Locked restore points exist only for a host whose LUNs are in one
     volume: ONTAP cannot lock snapshots on a volume that belongs to a consistency group ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)). For several volumes the three locked selections fail closed before anything is cloned,
     and `register_source` accepts such a host only with `snapshotSelection=latest`.
   - `matchDrsPit`: the newest locked snapshot not later than the DRS point in time.
   - `lastVerifiedGood`: the snapshot the last passed drill recorded (below).
   - `latest`: the old behaviour, a fresh drill snapshot of now (a consistency-group snapshot for several volumes).

   No matching locked snapshot: the drill fails closed and nothing is cloned; the message names the fix (set up
   the ladder, or `snapshotSelection=latest`). **Upgrading:** hosts registered before #180 have no ladder, so
   their drills fail this way until `onboard.sh` is rerun (it adds the ladder) or the host record sets `latest`.
   A recorded `anomaly.since` limits the choice to snapshots taken before it; a `since` without a time zone fails
   closed. The Automation parameter `SnapshotSelection` takes the same values (or `default`) for one run. Several volumes without a configured consistency group fail closed
   ([safety-model.md](./safety-model.md#fail-closed-rules)); only `latest` honours `allowInconsistentSnapshots`.
3. One FlexClone per volume, `drl_<id>_<volume>`, with the comment
   `drs-fsxn-drill instance=… job=… host=… expires=…` and the QoS policy `drs_drill_qos`. ONTAP gives a clone
   its parent's snapshot policy and snapshot locking, so a clone of a protected volume would take its own locked
   snapshots and teardown could not delete it until they expired (lab run 9, [#201](https://github.com/varunrai/fsx-ontap-drs/issues/201)). Right after creating the clone,
   `prepare` sets its snapshot policy to `none` (fails closed if that does not take) and turns snapshot locking
   off. If a scheduled snapshot already landed on the clone, ONTAP refuses the second step; the drill goes on with
   a warning, and the clone's teardown waits until that one lock expires.
4. An igroup `drl_<id>` containing only `…:drill-<id>`; the clone LUNs are mapped with the production LUN ids.
5. **Verified good.** When `finalize` reports the drill `Success` with no containment, the snapshot the clones
   came from becomes the host record's `lastVerifiedGood` (also kept in `verifiedHistory`, five newest), and its
   lock is extended to `VERIFIED_LOCK_HOURS` (default 840, 35 days: longer than the 30-day drill limit, so a host
   drilled on time always has a locked verified point), clipped to `LOCK_MAX_HOURS` and never shortened.
   Nothing is marked for a failed or contained drill, a `latest` drill snapshot (not locked), or a snapshot not
   older than a recorded anomaly. A drill of an older snapshot (`matchDrsPit`) adds it to `verifiedHistory` and
   extends its lock, but `lastVerifiedGood` stays the newer point. A marking error sends an SNS alert and never
   fails the drill.

### Recovery and failback (`prepare`)

1. If the host record already names this instance and IQN, this is a retry and nothing changes.
2. **Fence the old source.** Sessions of an instance that EC2 reports stopped or terminated are stale and ignored
   ([L-22](validation/evidence.md#l-22)). Live sessions from a running source fail closed unless `allowFenceStop` is set, in which case the
   source is force-stopped and the rotation goes ahead at once. There is no wait for its sessions to clear: ONTAP
   keeps a stopped server's sessions for about 12 minutes, so a wait never ended early, and the forced removal in
   the next step is what cuts LUN access ([L-37](validation/evidence.md#l-37)). `FENCE_WAIT_SECONDS` (default 0) brings back a wait if you want one.
3. **Rotate the IQN** in every production igroup: add `…:<host>-<id>`, force-remove the old IQN. The forced removal
   is the fence.
4. Update the host record (`iqn`, `instanceId`, `previousInstanceId`, `previousIqn`, `recoveredAt`).
5. **Clear the old sessions.** `vserver iscsi session shutdown` for every session of the old IQN, then one look
   5 s later. None left: ONTAP's session list is accurate at once. Sessions back while the old server is not stopping:
   it is still running (with no LUN access); the recovery continues and an SNS alert asks you to stop it. A server
   that is still shutting down from the fencing stop logs back in for a few seconds; that is noted, not alerted. A failure here is logged and
   never fails the recovery.
6. `open_network` later moves the instance to the production security group.

Failback is the same path in the other direction: LUNs never move. Reverse replication, a boot-disk-only agent
reinstall and a launch into AZ-A are described in the [lab guide](./lab-guide.md#failback).

### Clean-up

- When an instance terminates, EventBridge calls `teardown`: it deletes the instance's disk report, unmaps and
  deletes the igroup and clones, **purges the clones from the SVM recovery queue** (they would pin the snapshot
  for 12 hours, [L-16](validation/evidence.md#l-16)) and deletes the drill snapshot (consistency-group snapshots through the CG API).
  A clone ONTAP refuses to delete because of a locked snapshot (525058, [#201](https://github.com/varunrai/fsx-ontap-drs/issues/201)) is brought online, set to snapshot policy
  `none` and locking off, and deleted again; ONTAP accepts locking off only once no lock is running (lab run 9 saw
  an offline clone refused although its only lock had expired). A clone still locked is **held**: the rest of the
  teardown goes on, the clone's parent snapshot is kept, and the sweep reports it under `held` (not as an error)
  until its lock expires.
- A daily `sweep` tears down drills whose instance is gone and deletes orphaned `drl_*` snapshots that carry our
  marker. It alerts on expired drills that are still running and on anything it could not clean up. A failure on
  one drill is reported and never stops the sweep of the others.
- The sweep also checks every host record's restore point (`restorePoints` in its report): **missing** (no
  `lastVerifiedGood` yet), **expiring** (its lock ends within `VERIFIED_WARN_HOURS`, default 48, never more than
  half the verified lock; lab 1) or **expired** (the subject then says CRITICAL). Any entry sends the SNS alert; run a drill to verify a newer locked snapshot. Hosts on
  `snapshotSelection=latest` opted out and are skipped.
- An hourly `ladder_check` compares each protected volume's snapshot space with its previous sample. A jump sets
  the host's `anomaly` and freezes its verified point ([safety model](./safety-model.md#fail-closed-rules)).
- No clean-up ever deletes a locked snapshot, or one whose lock cannot be read.

## Components

| Component | Where |
|---|---|
| Orchestrator Lambda (stdlib ONTAP REST client, mode logic, workflows); layout [below](#orchestrator-code-layout) | [src/orchestrator/drs_fsxn](../src/orchestrator/drs_fsxn) |
| Guest library | [src/guest/FsxnDr.ps1](../src/guest/FsxnDr.ps1) |
| Terraform module (Lambda, SSM documents, EventBridge, IAM, SNS, security groups) and the Automation template | [modules/orchestrator/](../modules/orchestrator) |
| Lab infrastructure and the existing-server example | [examples/lab/](../examples/lab), [examples/existing/](../examples/existing) |
| Preflight checks | [src/onboarding/](../src/onboarding) |
| Operator scripts | [scripts/](../scripts) |
| Status page (local, read-only, plus an optional hosted Lambda; one or several file systems, one orchestrator deployment each) | [status-page/](../status-page), [status-page.md](./status-page.md) |
| Guest disk report `<prefix>/disks/<instance-id>` (drive letters on the status page, display only) | `Publish-FsxnDiskReport`, SSM association every 30 minutes |

### Orchestrator code layout

Package `drs_fsxn` in [src/orchestrator/drs_fsxn](../src/orchestrator/drs_fsxn). The workflows take their ONTAP client and
AWS adapter as arguments, so the unit tests run against in-memory fakes.

| Module | Role |
|---|---|
| [handler.py](../src/orchestrator/drs_fsxn/handler.py) | Lambda entry point: a table from action name to function, the EventBridge translation, the fail-closed notification, the lab-action gate |
| [workflows.py](../src/orchestrator/drs_fsxn/workflows.py) | `Orchestrator`, the mixins below on `OrchestratorBase`, and `prepare` |
| [base.py](../src/orchestrator/drs_fsxn/base.py) | Shared state and helpers: mode detection, the session check, plan building |
| [drill.py](../src/orchestrator/drs_fsxn/drill.py) | Drill preparation and snapshot selection, `teardown`, `sweep` |
| [recovery.py](../src/orchestrator/drs_fsxn/recovery.py) | Fencing, IQN rotation, clearing the old sessions |
| [launch.py](../src/orchestrator/drs_fsxn/launch.py) | `early_trigger`, `open_network`, `verify_sessions`, containment, `finalize` |
| [onboarding.py](../src/orchestrator/drs_fsxn/onboarding.py) | `register_source`, `inspect` |
| [lab.py](../src/orchestrator/drs_fsxn/lab.py) | `LabTools` (`lab_setup`, `lab_cleanup`), reachable only with `ENABLE_LAB_ACTIONS=true` |
| [config.py](../src/orchestrator/drs_fsxn/config.py), [logic.py](../src/orchestrator/drs_fsxn/logic.py) | Environment settings; the pure rules (mode, naming, ownership guards) |
| [ontap.py](../src/orchestrator/drs_fsxn/ontap.py), [aws.py](../src/orchestrator/drs_fsxn/aws.py), [preflight_facts.py](../src/orchestrator/drs_fsxn/preflight_facts.py) | The ONTAP REST client, the boto3 adapter, the read-only preflight facts |

### Host record `<prefix>/host/<HOST>`

Written only by the Lambda: created by `register_source` (validated against ONTAP) and updated on every recovery.
The example is a one-volume host. A host whose LUNs span volumes also has `consistencyGroup`, has
`snapshotSelection: "latest"` and never gets `lastVerifiedGood` ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)).

```json
{
  "hostname": "APP01",
  "iqn": "iqn.1991-05.com.microsoft:app01",
  "instanceId": "i-0abc…",
  "volumes": { "DATA": "D", "LOGS": "E" },
  "services": ["MSSQLSERVER"],
  "allowFenceStop": false,
  "snapshotSelection": "newestLocked",
  "sessionsPerTarget": 2,
  "bootLogin": false,
  "lastVerifiedGood": {
    "snapshot": "drsfsxn_hourly.2026-12-08_0905",
    "verifiedAt": "2026-12-08T09:40:12Z",
    "instanceId": "i-0def…",
    "jobId": "drsjob-…",
    "createTime": "2026-12-08T09:05:00Z",
    "lockUntil": "2026-12-15T09:40:12Z"
  },
  "verifiedHistory": [{ "snapshot": "drsfsxn_hourly.2026-12-08_0905", "…": "…" }],
  "anomaly": { "since": "2026-12-08T11:00:00Z", "volume": "app01_data", "signal": "snapshot-growth", "pct": 34.5, "frozen": true },
  "anomalyHistory": [{ "since": "…", "clearedAt": "…", "reason": "…" }]
}
```

`lastVerifiedGood` and `verifiedHistory` are written by `finalize` after a passed drill. `anomaly` is set by the
hourly `ladder_check`; while set, `anomaly.since` keeps drills and the verified mark to snapshots taken before
that time. `clear_anomaly` moves it to `anomalyHistory` (ten newest).

`register_source` accepts these keys as settings, plus `allowInconsistentSnapshots`; any other key is refused.
