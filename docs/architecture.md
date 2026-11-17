# Plan – Drill-aware DRS post-launch action for FSxN iSCSI LUNs

> Built, reviewed and lab-validated in two accounts before the repository refactor: drills, recovery
> (incl. a network partition), failback, path loss and FSxN HA failover. The post-refactor re-validation ran in
> 2026-11 and its findings are tracked in [revalidation-2026-11.md](./validation/revalidation-2026-11.md)
> (the fixes are not yet re-validated live). Review and lab findings: [REVIEW.md](./validation/REVIEW.md).
> Gaps: [GAPS.md](./validation/GAPS.md). Tests: [TEST-PLAN.md](./validation/TEST-PLAN.md).
> The safety layers and mode detection (§3-4) also have their own page: [safety-model.md](./safety-model.md).

## 1. Scope

| #   | Scope                                                                                                                           | Lab evidence                                 |
| --- | ------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------- |
| S1  | Windows Server EC2: C: on EBS (replicated by DRS), all data disks are iSCSI LUNs on FSxN                                        | Windows Server 2022 source with 2 LUNs       |
| S2  | FSxN **Multi-AZ** in the same Region; DR target is **another AZ** of that Region. Cross-Region DR is out of scope (G-20)        | HA failover under I/O: 0 errors (T-18)       |
| S3  | Native MPIO (MSDSM, ALUA) with two sessions to each of the two iSCSI LIFs (one per FSxN node / AZ)                              | Path loss and node failover tolerated (T-18) |
| S4  | DRS replicates **only the boot disk** (agent `--devices`)                                                                       | 1 replicated disk, also after reboots (T-02) |
| S5  | N LUNs across M volumes per server (multi-volume requires an ONTAP consistency group); one host per IQN, no WSFC/shared igroups | CG-consistent clones (T-10)                  |

## 2. Why this works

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

- **Recovery**: production LUNs are already available in AZ-B through the
  surviving FSxN node. Recovery = boot C: in AZ-B, fence the old host (IQN rotation),
  log in to the same LUNs. No data copy, RPO for data ≈ 0 (synchronous HA).
- **Drill**: FlexClones are instant, space-efficient, and writable. The drill
  instance gets clones of the same LUNs; production keeps running.

## 3. Safety model

| Layer              | Control                                                                                                                                                                                                               | Protects against                                                                                                          |
| ------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| Network            | Every DRS-launched instance boots in an **isolated SG** (HTTPS only). The trigger removes inherited persistent logins and **reboots while isolated** (L-17). iSCSI is opened only after the guest has its unique IQN. | Replica logging in to production at boot (G-01), drill reaching AD/apps (G-11), one launch template for both modes (G-25) |
| Identity           | Unique IQN per instance: `…:drill-<id>` (drill igroup only) or `…:<host>-<id>` (recovery)                                                                                                                             | Same IQN on source and replica (G-03)                                                                                     |
| ONTAP fence        | Recovery **rotates** the production igroup initiator (add new, force-remove old)                                                                                                                                      | Old source returning after a partition (G-23), live sessions (G-02)                                                       |
| Decision           | Mode from two DRS signals (`isDrill` + job `initiatedBy`), re-derived at every privileged step; fail closed                                                                                                           | Wrong mode (G-05)                                                                                                         |
| Gate / containment | `verify_sessions` after login (before any disk work) and `finalize` re-check sessions; any unexpected IQN re-isolates the instance and fails the action; every failure re-isolates drills                             | Anything the above missed                                                                                                 |
| Ownership          | Only the Lambda can modify ONTAP or the host record; destructive ONTAP ops only on `drl_*` FlexClones carrying the marker comment                                                                                     | Teardown touching production (G-14)                                                                                       |

## 4. Mode detection

1. `drs:DescribeRecoveryInstances` (recoveryInstanceID = EC2 instance ID) → `isDrill`, `jobID`,
   `sourceServerID`, `pointInTimeSnapshotDateTime`.
2. `drs:DescribeJobs` → `initiatedBy` (`START_DRILL`, `START_RECOVERY`, `FAILBACK`, `DIAGNOSTIC`).
3. `ModeOverride` (break-glass) is used only when a signal is unavailable; a contradiction fails.

| Signals                                         | Mode            |
| ----------------------------------------------- | --------------- |
| `isDrill=true` + `START_DRILL`                  | drill           |
| `isDrill=false` + `START_RECOVERY` / `FAILBACK` | recovery        |
| `DIAGNOSTIC`                                    | noop            |
| anything else                                   | **fail closed** |

## 5. Post-launch action

DRS runs the **Command** document `<prefix>-PostLaunchTrigger` on the launched instance (DRS has no
documented `DYNAMIC` value for the launched instance ID — lab finding L-11). The trigger:

1. removes persistent iSCSI logins inherited from the source and **reboots while isolated**
   (`exit 3010`; SSM re-runs the trigger after the reboot) — mandatory, see L-17;
2. reads its instance ID from IMDSv2, starts the Automation `<prefix>-AttachLuns` for itself,
   waits, and exits non-zero unless it succeeded, so DRS marks the launch SUCCEEDED/FAILED.

A drill takes ~28 min end to end; ~85 % is DRS conversion and Windows boot, the attach Automation
itself ~2.5 min (L-29).

```
WaitForSsmOnline
Prepare        executeScript → Lambda prepare        (mode, plan; drill clones | fence + IQN rotation)
BranchOnMode   noop → Finalize
GuestIdentity  runCommand Phase=identity             (unique IQN, 0 persistent targets, drill: DNS registration off)
OpenNetwork    executeScript → Lambda open_network   (drill: isolated + drill-iscsi SG | recovery: prod SG)
GuestLogin     runCommand Phase=login                (persistent logins with the new IQN, MPIO check)
VerifySessions executeScript → Lambda verify_sessions (only the assigned IQN logged in, else re-isolate + fail)
GuestAttach    runCommand Phase=attach               (online, letters, restart services; schedules the disk report)
Finalize       executeScript → Lambda finalize       (containment check + SNS)
on failure     NotifyFailure (re-isolates drills) → FailExecution (DRS marks the action failed)
```

All Lambda calls use one `aws:executeScript` invoker ([invoke_orchestrator.py](../modules/orchestrator/ssm/invoke_orchestrator.py))
so a function error always fails the step. A failure only ever isolates DRS recovery instances (B-22).
ONTAP GETs wait up to 150 s for the management endpoint, which follows FSxN's active AZ (L-33);
writes never retry.

### 5.1 Drill (Lambda `prepare`)

1. Host record → production LUNs = LUN maps of igroups containing the host IQN (`drl_*` excluded).
2. Snapshot: one volume → volume snapshot (or newest ≤ DRS PIT with `matchDrsPit`); several
   volumes → **consistency-group snapshot** (fail closed if no CG configured).
3. FlexClone per volume `drl_<id>_<vol>`, comment `drs-fsxn-drill instance=… job=… host=… expires=…`,
   QoS policy `drs_drill_qos`.
4. igroup `drl_<id>` with only `…:drill-<id>`; map clone LUNs with the production LUN IDs.
5. Plan: drill IQN, iSCSI LIFs, clone serials, services, volume letters, DNS registration off.

### 5.2 Recovery / failback (Lambda `prepare`)

1. If the host record already names this instance + IQN → retry, nothing to change.
2. Fence: sessions of the old IQN from an instance EC2 reports stopped/terminated are stale and
   ignored (L-22); live sessions from a running old source → fail closed unless `allowFenceStop`,
   then force-stop it and wait up to 240 s. A partitioned running source holds its sessions for
   ~12 min; after that the rotation alone fences it (T-20, L-34).
3. Rotate the IQN in every production igroup (add `…:<host>-<id>`, force-remove the old IQN).
4. Update host record: `iqn`, `instanceId`, `previousInstanceId`, `previousIqn`, `recoveredAt`.
5. `open_network` later moves the instance to the production SG.

Failback is the same path; LUNs never move:

1. `aws drs reverse-replication --recovery-instance-id <AZ-B instance>` (reuses the source server).
2. **Reinstall the agent on the AZ-B instance with `--devices` boot disk only** (`scripts/install-drs-agent.sh <instance>`),
   otherwise the iSCSI LUNs are replicated too (G-31).
3. Wait for recovery snapshots (DRS may keep showing `INITIATING`), set the launch subnet to AZ-A
   (`LAUNCH_SUBNET_ID=<prod subnet> scripts/configure-drs.sh`), start a recovery.
4. The post-launch action fences the AZ-B instance (stop) and rotates the IQN again.

### 5.3 Clean-up

- EventBridge EC2 `terminated` → `teardown`: delete the instance's disk report; unmap, delete
  igroup and clones (if `drl_<id>` resources exist), **purge the clones from the SVM recovery queue** (they would pin the snapshot for
  12 h), delete the drill snapshot (CG snapshots via the CG API).
- Daily `sweep`: tears down drills whose instance is gone, deletes orphaned `drl_*` snapshots carrying
  our marker, alerts on expired drills still running.

## 6. Components

| Component                                                                                          | Where                                                  |
| -------------------------------------------------------------------------------------------------- | ------------------------------------------------------ |
| Orchestrator Lambda (stdlib ONTAP REST client, mode logic, workflows)                              | [src/orchestrator/drs_fsxn](../src/orchestrator/drs_fsxn) |
| Guest library (identity, attach, lab helpers)                                                      | [src/guest/FsxnDr.ps1](../src/guest/FsxnDr.ps1)        |
| Automation template + invoker                                                                      | [modules/orchestrator/ssm/](../modules/orchestrator/ssm) |
| Terraform module (Lambda, SSM documents, EventBridge, IAM, SNS, security groups)                   | [modules/orchestrator/](../modules/orchestrator)       |
| Lab infrastructure (VPC, FSxN, Windows source) and the existing-server example                     | [examples/lab/](../examples/lab), [examples/existing/](../examples/existing) |
| Onboarding checks                                                                                  | [src/onboarding/](../src/onboarding)                   |
| Ops/test scripts                                                                                   | [scripts/](../scripts)                                 |
| Status page (local, read-only; optional hosted Lambda, below)                                     | [status-page/](../status-page)                         |
| Guest disk report `<prefix>/disks/<instance-id>` (drive letters for the status page; display only) | `Publish-FsxnDiskReport`, SSM association every 30 min |

Optionally (`enable_status_page`, off by default) the module also deploys a read-only hosted status Lambda behind a Function URL
(`modules/orchestrator/status_page.tf` and `status_page_iam.tf`). It runs in the VPC, reads ONTAP with its own read-only user,
and serves redacted data. In this phase the URL has no authentication; see [docs/status-page.md](status-page.md).

### 6.1 Host record `/drs-fsxn/host/<HOST>` (written only by the Lambda)

```json
{
  "hostname": "APP01",
  "iqn": "iqn.1991-05.com.microsoft:app01",
  "instanceId": "i-0abc…",
  "consistencyGroup": "cg_app01",
  "volumes": { "DATA": "D", "LOGS": "E" },
  "services": ["MSSQLSERVER"],
  "allowFenceStop": false,
  "snapshotSelection": "latest",
  "sessionsPerTarget": 2
}
```

Created by `register_source` (validated against ONTAP), updated on every recovery.

### 6.2 Onboarding a production server

`scripts/onboard.sh` alone performs steps 1-4 (it runs `scripts/preflight.sh` first and aborts on any FAIL; see [onboarding.md](./onboarding.md)). Step 5 is not automated: `preflight.sh` checks the server, FSxN and ONTAP, not the recovery role's IAM permissions.

1. Tag the instance `drs-fsxn:host=<HOST>` (fencing may only stop tagged instances; the disk-report
   association targets the tag; DRS copies it to drill/recovery instances).
2. Install the DRS agent with `--devices` = boot disk only (G-04) (`scripts/install-drs-agent.sh`).
3. `register_source` with hostname, instance ID, IQN and settings.
4. `scripts/configure-drs.sh`: launch template (source instance type, DR subnet, isolated SG, recovery profile)
   - launch action.
5. Manual: simulate `ssm:StartAutomationExecution` as the recovery role (L-27) and run a drill (`onboard --drill` starts the drill).

No other change to the production server except the `drs-fsxn:host` tag that `onboard` sets on the instance. The tag
enrols the server in the `<prefix>-DiskReport` SSM association, which every 30 minutes runs a PowerShell document on it
(as SYSTEM, through SSM Agent): it rewrites the guest library `C:\ProgramData\FsxnDr\FsxnDr.ps1`, reads the iSCSI disks, drive
letters and free space, and writes `<prefix>/disks/<instance-id>` with `ssm:PutParameter` (best effort; a failure is logged
and ignored). It does not log in, log out, mount or write to any disk. It is read-only toward the disks and iSCSI
sessions but not toward the server's file system (the library and `C:\ProgramData\FsxnDr\logs`).

## 7. Phased delivery

| Phase | Deliverable                                                                             | Status                                                  |
| ----- | --------------------------------------------------------------------------------------- | ------------------------------------------------------- |
| 0     | Customer answers ([GAPS.md §4](./validation/GAPS.md#4-open-questions-for-the-customer)) | open                                                    |
| 1     | Lab Terraform + bootstrap                                                               | ✅                                                      |
| 2     | Verify DRS/ONTAP behaviour                                                              | ✅ (findings L-1…L-35)                                  |
| 3     | Orchestrator, guest library, trigger, Automation                                        | ✅                                                      |
| 4     | Drill end-to-end, production unaffected                                                 | ✅ drills 5–7                                           |
| 5     | Recovery + fencing; failback                                                            | ✅ T-19, T-21                                           |
| 6     | Resilience tests (partition, path loss, HA failover, reboots, consistency)              | ✅ all but T-13/T-17c                                   |
| 6b    | Runbooks, alarms, CHAP, least-privilege ONTAP role                                      | open ([REVIEW.md §4](./validation/REVIEW.md#4-pending)) |
| 7     | Optimize, publish as a standalone repository                                            | open                                                    |
