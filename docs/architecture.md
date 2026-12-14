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
copy outside the file system; both are described under [Locked restore points (the ladder)](#locked-restore-points-the-ladder).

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
soon as the instance's SSM agent is online ([#150](https://github.com/varunrai/fsx-ontap-drs/issues/150)). EC2 can
report one launch as `running` twice; the Lambda starts the Automation with a client token derived from the instance
id, so the second event gets the first run back instead of a second run. The trigger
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
GuestIdentity  guest, Phase=identity  waits for DRS post-convert; unique IQN, no persistent targets, drill: DNS off
OpenNetwork    Lambda open_network    drill: isolated + drill-iSCSI SG; recovery: production SG
GuestLogin     guest, Phase=login     persistent logins with the new IQN, MPIO check
VerifySessions Lambda verify_sessions only the assigned IQN logged in, else re-isolate and fail
GuestAttach    guest, Phase=attach    disks online, letters restored, services restarted
Finalize       Lambda finalize        containment check and SNS notification
on failure     NotifyFailure (re-isolates drills, and recoveries with a wrong or uncheckable IQN) -> FailExecution
```

GuestIdentity first waits until DRS's post-convert step has finished on the instance
([#244](https://github.com/varunrai/fsx-ontap-drs/issues/244)). That step runs on every launch. On a FAST launch it is
done about 40 seconds after boot. On an OPTIMAL launch it resets the network adapter and restarts Windows a few minutes
after boot, and finishes about 10 minutes after the first boot. It is finished when
`C:\Program Files (x86)\AWS Replication Agent\post_launch_scripts_ran` holds the instance's own ID. The wait is bounded
by the plan's `postConvertWaitSeconds` (900) and fails closed. Post-convert's restart usually cuts the step off, so
GuestIdentity has `maxAttempts: 2`: it runs once more after the reboot and finds post-convert finished.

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
   - `lastVerifiedGood`: the snapshot the last passed drill recorded (below). It is used as recorded: the code checks
     only that every volume still has it, not its lock and not a recorded `anomaly.since`.
   - `latest`: the old behaviour, a fresh drill snapshot of now (a consistency-group snapshot for several volumes).

   No matching locked snapshot: the drill fails closed and nothing is cloned; the message names the fix (set up
   the ladder, or `snapshotSelection=latest`). **Upgrading:** hosts registered before #180 have no ladder, so
   their drills fail this way until `onboard.sh` is rerun (it adds the ladder) or the host record sets `latest`.
   A recorded `anomaly.since` limits `newestLocked` and `matchDrsPit` to snapshots taken before it; a `since`
   without a time zone fails closed. The Automation parameter `SnapshotSelection` takes the same values (or `default`) for one run. Several volumes without a configured consistency group fail closed
   ([safety-model.md](./safety-model.md#fail-closed-rules)); only `latest` honours `allowInconsistentSnapshots`.
3. One FlexClone per volume, `drl_<id>_<volume>`, with the comment
   `drs-fsxn-drill instance=… job=… host=… expires=…` and the QoS policy `drs_drill_qos` (QoS policy names are unique across the cluster, so a second SVM on the
   same file system gets `drs_drill_qos_<svm>`, [#248](https://github.com/varunrai/fsx-ontap-drs/issues/248)). ONTAP gives a clone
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
   fails the drill. The drill's `finalize` notification carries `verifiedGood` (the snapshot and its `lockUntil`),
   or `verifiedGood: null` with `verifiedGoodNotMarked`, the reason nothing was marked.

### Recovery and failback (`prepare`)

1. If the host record already names this instance and IQN, this is a retry and nothing changes.
2. **Fence the old source.** Sessions of an instance that EC2 reports stopped or terminated are stale and ignored
   ([L-22](validation/evidence.md#l-22)). Live sessions from a running source fail closed unless `allowFenceStop` is set, in which case the
   source is force-stopped and the rotation goes ahead at once. There is no wait for its sessions to clear: ONTAP
   keeps a stopped server's sessions for about 12 minutes, so a wait never ended early, and the forced removal in
   the next step is what cuts LUN access ([L-37](validation/evidence.md#l-37)). `FENCE_WAIT_SECONDS` (default 0) brings back a wait if you want one.
3. **Rotate the IQN** in every production igroup: add `…:<host>-<id>`, force-remove the old IQN. The forced removal
   is the fence. Before step 2 the record gets `pendingIqn` and `pendingInstanceId`, so a rotation that stops
   half-way does not block a recovery launched on another instance: that one accepts and removes the pending IQN as
   well, and fences its instance like the old source ([#291](https://github.com/varunrai/fsx-ontap-drs/issues/291)).
4. Update the host record (`iqn`, `instanceId`, `previousInstanceId`, `previousIqn`, `recoveredAt`; the pending keys
   are removed).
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
  the host's `anomaly` and freezes its verified point ([safety model](./safety-model.md#fail-closed-rules)). The
  same run checks that the ladder still gives each host what it was onboarded with and records `ladderDrift` when
  it does not ([drift check](#drift-check-202)).
- No clean-up ever deletes a locked snapshot, or one whose lock cannot be read.

## Locked restore points (the ladder)

A Multi-AZ file system survives the loss of an AZ, but it does not protect a LUN from what is written to it. Ransomware,
a bad deploy or an accidental delete damages the production LUN, and that same LUN is what a recovery attaches. The
**ladder** is the answer to that ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)): a series of ONTAP
snapshots of the host's volume, taken on a schedule and **locked** so that nobody can delete them before they expire,
not the orchestrator, not a drill teardown and not an ONTAP administrator. Each one is a point the LUNs can be put
back to in seconds. The [AWS Backup copy](./onboarding.md#backup-copy-aws-backup) is the second layer, outside the
file system.

### The parts

| Part | What it is |
|---|---|
| Snapshot policy `drsfsxn_ladder` | One ONTAP snapshot policy per SVM, shared by every host on it. Each **copy** in it names an ONTAP schedule (`5min`, `8hour`, `hourly`, `daily`, `weekly`), how many snapshots of that schedule to keep (`count`) and how long each one is locked (`retention_period`). Its snapshots are named `drsfsxn_<schedule>.<date>_<time>`. |
| Snapshot locking | `snapshot_locking_enabled` on the volume (ONTAP tamperproof snapshots). With it on, every snapshot the policy takes carries `snaplock_expiry_time` = creation time + the copy's retention. |
| The host's volume | All of the host's LUNs in **one volume** outside any consistency group: ONTAP refuses locking on consistency-group members (code 918636, [#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)). A volume snapshot is consistent across the LUNs in it. A host whose LUNs span volumes has no ladder; it uses `snapshotSelection=latest` and the AWS Backup copy. |
| Host record keys | `ladder` (the baseline: what the host asked for), `lastVerifiedGood` and `verifiedHistory` (the newest locked snapshot a drill proved good), `anomaly` and `anomalyHistory` (the ransomware signal), `ladderDrift` (the ladder was weakened). See the [host record](#host-record-prefixhosthost). |
| Limits | `lock_max_hours` (default 840 h, 35 days; the lab uses 3 h) caps every lock the code sets and every retention `ensure_ladder` accepts. `verified_lock_hours` (default 840 h) is how long a drill keeps the point it verified. |

The default ladder is `hourly:24:24,daily:7:168`: an hourly snapshot kept and locked for 24 hours (24 of them) and a
daily one kept and locked for 7 days (7 of them). At any moment the host can go back to any of the last 24 hours, to
any of the last 7 days, and to the last point a drill verified. The lab uses `5min:12:1` (a snapshot every 5
minutes, locked for 1 hour) so that a teardown never waits long.

### What a lock does and does not stop

Measured as the ONTAP admin in lab run 9 ([R-02](validation/evidence.md#r-02)):

| Attempt | Result |
|---|---|
| Delete a locked snapshot | refused, 524481 |
| Move its expiry earlier | refused, 6735178 |
| Turn locking off on the volume | refused while any lock runs, 524849 |
| Delete the volume (and so the file system) | refused while any lock runs, 525058 |
| Shorten the policy's retention, lower a count, disable or detach the policy | **accepted**: existing locks stay, new snapshots are weaker or stop. The [drift check](#drift-check-202) catches this within an hour |
| Lengthen a lock | accepted (the code only ever extends, and never past `lock_max_hours`) |

The same rule binds the operator: a volume with a running lock cannot be deleted, and nor can its file system. That
is why every lock is capped, and why `lab-down.sh --wait-locks` waits for the last one to run out before tearing a lab
down. Locked snapshots also keep every block that was overwritten after them for their whole retention: size the
volume for what the workload rewrites in the longest retention ([R-F4](validation/evidence.md#r-f4)).

### Lifecycle

1. **Onboarding** (`onboard.sh` step 3, Lambda action `ensure_ladder`). Refuses a host whose LUNs span volumes or
   whose volume is in a consistency group, and any retention over `lock_max_hours`, before it changes anything. It
   then creates the policy, or lengthens the one that exists (it never lowers a count or a retention and never drops a
   schedule, because other hosts share it), attaches it to the volume, turns locking on and reads both back, failing
   closed if they did not take. It records the host's `ladder` baseline and takes a first locked snapshot so a drill
   works straight away. Re-running it repairs a weakened ladder and never shortens a lock.
2. **Every schedule tick** ONTAP takes a snapshot and locks it. It removes the oldest snapshots beyond a copy's
   `count`, but never one whose lock is still running, so keep `count` × interval close to the retention.
3. **Drills** clone a locked snapshot by default (`snapshotSelection`): `newestLocked`, or `matchDrsPit` (the newest
   locked snapshot at or before the DRS point in time). `lastVerifiedGood` clones the recorded verified point only
   while it is still locked. With an anomaly recorded, all three count only snapshots taken strictly before its
   `since`. The clone gets
   policy `none` and locking off at once, so
   it never takes locked snapshots of its own ([#201](https://github.com/varunrai/fsx-ontap-drs/issues/201)).
4. **A passed drill** marks the snapshot it cloned as `lastVerifiedGood` and extends its lock to
   `verified_lock_hours`. The daily `sweep` alerts when a host has no verified point, when its lock is ending, or
   when it has ended.
5. **Every hour** `ladder_check` runs two checks: the anomaly check and the drift check (below).
6. **Restore** (`scripts/restore-lun.sh`, Lambda action `restore_luns`, never automatic). With the host stopped it
   keeps the current state as an unlocked `pre_restore_<epoch>` snapshot and puts each LUN back with single-file
   SnapRestore from the chosen snapshot (default `lastVerifiedGood`); every newer snapshot stays. While the host has
   an anomaly, only a snapshot taken before its `since` is used: the default becomes the newest verified point older
   than it ([safety model](./safety-model.md#fail-closed-rules)). Lab run 9: 3 to 4 s on ONTAP, about 2 min
   40 s to 5 min from host stop to healthy disks ([R-06](validation/evidence.md#r-06)).
7. **The AWS Backup copy** backs up every volume tagged `drs-fsxn:protect=true` to a vault outside the file system,
   optionally copied to a logically air-gapped vault and to another account or Region. A volume restored from it
   carries no locks ([R-10](validation/evidence.md#r-10)).

### Anomaly check

Every hour `ladder_check` compares each protected volume's snapshot space with the previous hour's sample. Snapshot
space grows when blocks are overwritten, so a rewrite of much of the volume in an hour, which is what ransomware
does, shows here. Growth of `anomaly_growth_pct` (default 20) percent of the volume per hour sets `anomaly` on the
host with `since` = the previous sample's time, extends the verified point's lock and sends
`DRS-FSxN ANOMALY <host>`. While it is set, drills, restores and the verified mark only use snapshots taken before
`since`; a restore without `--snapshot` takes the newest verified point older than it. Only an operator clears the
anomaly (`clear_anomaly`). Details and edge cases: [safety model](./safety-model.md#fail-closed-rules).

### Drift check (#202)

An administrator cannot remove existing locks, but can weaken the ladder that makes new ones. The same hourly run
compares, for every host with locked restore points, the ladder with the host's `ladder` baseline:

- the policy `drsfsxn_ladder` exists and is enabled;
- every baseline schedule is still in it, with a count and a retention at least the baseline's;
- no copy locks longer than `lock_max_hours` (a lock longer than the cap would make the environment undeletable);
- the volume still uses the policy and still has locking on;
- the ladder still takes snapshots: the newest ladder snapshot, locked or not, is no older than twice the shortest
  baseline interval, and at least one hour (a retention shorter than its interval, such as `daily:7:12`, leaves
  hours without a running lock while the ladder works, so that alone is not a stall).

A host onboarded before #202 has no baseline; its first check takes the policy as it is then and marks the baseline
`assumed`. The policy is then not judged against itself, but the volume, locking and stall checks still run, so a
detached or stalled ladder alerts on that first check. Drift is recorded as `ladderDrift = {since, problems}` with one alert,
`DRS-FSxN LADDER DRIFT <host>`, when it appears or its problems change, and one `DRS-FSxN ladder restored <host>` when
it is gone. The fix is to find out who changed the ladder and re-run onboarding with the host's `--ladder` (the alert
and the status page give the command). A copy over `lock_max_hours` or with an unreadable retention must first be
shortened or fixed on ONTAP, because onboarding refuses it, and a host whose LUNs span volumes must first move them
into one volume or go to `snapshotSelection=latest`; the alert says so. A host switched to `latest` loses its
`ladderDrift`. Nothing is repaired automatically, nothing is frozen and drills are not
blocked: drift means new restore points are weaker, not that data is damaged. A read that fails is a run error
("ladder check needs attention"), never a drift and never a clear.

## Components

| Component | Where |
|---|---|
| Orchestrator Lambda (stdlib ONTAP REST client, mode logic, workflows); layout [below](#orchestrator-code-layout) | [src/orchestrator/drs_fsxn](../src/orchestrator/drs_fsxn) |
| Guest library | [src/guest/FsxnDr.ps1](../src/guest/FsxnDr.ps1) |
| Terraform module (Lambda, SSM documents, EventBridge, IAM, SNS, security groups) and the Automation template | [modules/orchestrator/](../modules/orchestrator) |
| AWS Backup copy of the protected volumes (optional) | [modules/backup/](../modules/backup), [onboarding](./onboarding.md#backup-copy-aws-backup) |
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
| [backends.py](../src/orchestrator/drs_fsxn/backends.py), [router.py](../src/orchestrator/drs_fsxn/router.py) | The backend registry and the `Router` that sends each action to the backend (file system) of its host ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125)) |
| [workflows.py](../src/orchestrator/drs_fsxn/workflows.py) | `Orchestrator`, the mixins below on `OrchestratorBase`, and `prepare` |
| [base.py](../src/orchestrator/drs_fsxn/base.py) | Shared state and helpers: mode detection, the session check, plan building |
| [drill.py](../src/orchestrator/drs_fsxn/drill.py) | Drill preparation and snapshot selection, `teardown`, `sweep` |
| [recovery.py](../src/orchestrator/drs_fsxn/recovery.py) | Fencing, IQN rotation, clearing the old sessions |
| [launch.py](../src/orchestrator/drs_fsxn/launch.py) | `early_trigger`, `open_network`, `verify_sessions`, containment, `finalize` |
| [onboarding.py](../src/orchestrator/drs_fsxn/onboarding.py) | `register_source`, `inspect` |
| [restore_points.py](../src/orchestrator/drs_fsxn/restore_points.py) | Locked restore points ([below](#locked-restore-points-the-ladder)): the shared helpers, `ensure_ladder`, the verified mark after a passed drill |
| [ladder_check.py](../src/orchestrator/drs_fsxn/ladder_check.py) | `ladder_check` (anomaly, freeze and drift), `clear_anomaly` |
| [restore.py](../src/orchestrator/drs_fsxn/restore.py) | `restore_luns` |
| [lab.py](../src/orchestrator/drs_fsxn/lab.py) | `LabTools` (`lab_setup`, `lab_cleanup`, `lab_release_ladder`), reachable only with `ENABLE_LAB_ACTIONS=true` |
| [config.py](../src/orchestrator/drs_fsxn/config.py), [logic.py](../src/orchestrator/drs_fsxn/logic.py) | Environment settings; the pure rules (mode, naming, ownership guards) |
| [ontap.py](../src/orchestrator/drs_fsxn/ontap.py), [aws.py](../src/orchestrator/drs_fsxn/aws.py), [preflight_facts.py](../src/orchestrator/drs_fsxn/preflight_facts.py) | The ONTAP REST client, the boto3 adapter, the read-only preflight facts |

### Several file systems: backends ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125))

One orchestrator Lambda can serve several FSx for ONTAP file systems ("backends"). The registry is one JSON object in
the SSM parameter that `BACKENDS_PARAM` names:

```json
{
  "fs1": { "ontapHost": "198.51.100.10", "secretArn": "arn:aws:secretsmanager:…", "svm": "svm1", "fsxId": "fs-…" },
  "fs2": { "ontapHost": "198.51.100.20", "secretArn": "arn:aws:secretsmanager:…", "svm": "svm2", "paramPrefix": "/drs-fsxn2" }
}
```

Without `BACKENDS_PARAM` the Lambda has one backend, `default`, built from `ONTAP_HOST`, `ONTAP_SECRET_ARN`,
`SVM_NAME` and `PARAM_PREFIX`, and behaves exactly as before. A missing or invalid registry fails every action.

- A host record lives under its backend's `paramPrefix` (default: `PARAM_PREFIX`) and may name its backend
  (`"backend": "fs2"`). A record that names none belongs to the only backend on its prefix, else to `default` when
  `default` shares that prefix; on a prefix shared without `default`, every record must name its backend. So a
  deployment that ran one copy per file system migrates without moving or rewriting records, by giving each backend
  its old prefix. `register_source` takes an optional `backend`.
- `sweep` and `ladder_check` report (and notify) host records that no backend owns, which would otherwise drop out of
  monitoring. ladder_check samples of a backend other than `default` live under `<prefix>/ladder/<backend>/`.
- Launch actions (`prepare`, `open_network`, `verify_sessions`, `finalize`) follow the instance to its DRS source
  server, its hostname and its host record. `ensure_ladder`, `restore_luns` and `clear_anomaly` follow the hostname.
  Routing **fails closed** when no backend, an unknown backend or several backends claim the host, when a record
  sits under another backend's prefix, or when it is unreadable. A routing failure in `verify_sessions` or
  `finalize`, after the network may have been opened, first puts the instance back in the isolated security group.
- `teardown`, `sweep` and `ladder_check` run on every backend. One unreachable backend fails only its own part: the
  others still run, and the failure is notified (teardown raises after all backends ran, so the event is retried).
- Each backend's orchestrator acts only on its own host records, also when backends share a prefix.
- `inspect`, `ontap_get`, `preflight_facts` and the lab actions take an optional `backend` (default: the only backend,
  else the one named `default`).

One Lambda that can read every backend's ONTAP secret has a wider blast radius than one deployment per file system;
the owner chose that trade-off (#125).

#### Terraform: `file_systems` (phase 2)

The orchestrator module takes either the single form (`fsxn_management_ip`, `svm_name`, `ontap_secret_arn`,
`fsxn_security_group_id`, and optionally `fsxn_file_system_id` and `status_ontap_*`) or `file_systems`, a map of
file systems by registry name. Mixing both, or giving neither, fails the plan.

```hcl
file_systems = {
  default = {                                   # the existing file system: keeps /<name_prefix> and its rules
    management_ip           = "198.51.100.10"
    svm_name                = "svm1"
    ontap_secret_arn        = "arn:aws:secretsmanager:…"
    security_group_id       = "sg-…"
    file_system_id          = "fs-…"            # optional; the status page needs it
    status_ontap_secret_arn = "arn:aws:secretsmanager:…"  # optional; read-only user for the status page
  }
  fs2 = { … }                                   # host records under /<name_prefix>-fs2
}
```

- One SSM prefix per file system. Only `default` keeps `/<name_prefix>`; every other one gets
  `/<name_prefix>-<name>`, also when it is the only one, so adding a file system never moves another one's records. `param_prefix` overrides it (for example, an existing deployment's prefix). Two file
  systems on one prefix, or on the same management IP and SVM, fail the plan.
- The module writes the registry to `/<name_prefix>/backends` and sets `BACKENDS_PARAM` instead of `ONTAP_HOST`,
  `ONTAP_SECRET_ARN` and `SVM_NAME`. `PARAM_PREFIX` stays the deployment prefix.
- The Lambda role may read exactly the registry's secrets (no wildcard), host records and ladder samples under every
  prefix, and the registry parameter. `modules/orchestrator/tests/registry.tftest.hcl` checks this with mock
  providers (`terraform test`, in CI).

#### Lab and scripts (phase 3)

- `examples/lab` runs one orchestrator with `file_systems`: the primary file system is `default`, each
  `additional_file_systems` name is registered under itself. `examples/lab/tests/registry.tftest.hcl` checks the
  mapping (plan with mock providers, in CI).
- The scripts keep two prefixes apart: the deployment prefix (`DRS_FSXN_PREFIX` / `param_prefix`: the registry, the
  DiskReport association, disk reports) and the chosen file system's prefix (its host records, onboarding progress,
  backup results). `common.sh` `resolve_backend` reads the registry; `with_backend` adds `"backend"` to
  `register_source`, `inspect`, `preflight_facts`, `ontap_get` and the lab actions. No registry is the single form;
  any other read error fails closed; several file systems and no name refuse
  ([onboarding](./onboarding.md#several-file-systems-on-one-orchestrator)).
- `lab-down.sh` runs each per-file-system step once per registry name on the one Lambda and reads both teardown
  result shapes (`held`/`removed`, or `backends.<name>.held`/`.removed`).
- Every file system's security group gets the drill and recovery iSCSI rules and ONTAP REST from the Lambda; the
  drill-iSCSI SG may reach each of them. The primary file system keeps the single form's resource addresses and the
  others' rules are keyed by name. The primary is `primary_file_system`, else `default`, else the only entry
  ([#314](https://github.com/varunrai/fsx-ontap-drs/issues/314)). With several entries and no `default`, the plan
  stops until `primary_file_system` names one (the one first by name, for a deployment that had this layout already),
  because "first by name" moved its rules whenever a name sorting earlier was added. Give the file system you start
  with the name `default`, or set `primary_file_system`. The recovery iSCSI rules are keyed by position in
  `recovery_security_group_ids`: only append to that list. Entries
  that share a security group (two SVMs of one file system) set `manage_security_group_rules = false` on all but
  one, or the plan fails: AWS refuses a duplicate rule.
- Disk reports stay under `/<name_prefix>/disks/` for every file system: the guest's DiskReport document knows only
  the deployment prefix (`Config.deployment_prefix`).
- The status page shows every file system (see [status-page.md](status-page.md)).
- The module output `backends` lists each file system's `param_prefix`, `file_system_id` and `svm_name`.

**Moving a single-form deployment to `file_systems`:** name the existing file system `default` and leave its
`param_prefix` unset. Its host records, security-group rules and Lambda tags stay where they are; only the
registry parameter and the new file systems' resources are added. A deployment that runs one copy of the module per
file system moves to one copy by giving each retired copy's file system an entry with its old `param_prefix`; the
order and checks are in [onboarding](./onboarding.md#moving-several-deployments-into-one), with what one
orchestrator does not do yet (recovery security groups are deployment-wide,
[#257](https://github.com/varunrai/fsx-ontap-drs/issues/257)).

Lab run 10 validated phases 1 to 3 with three file systems, one of them a second SVM on the primary file system
([evidence section 7](validation/evidence.md#7-several-file-systems-and-svms-on-one-orchestrator-2026-12)).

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
  "anomalyHistory": [{ "since": "…", "clearedAt": "…", "reason": "…" }],
  "ladder": { "copies": [{ "schedule": "hourly", "count": 24, "retentionHours": 24 }], "setAt": "2026-12-08T09:00:00Z" },
  "ladderDrift": { "since": "2026-12-09T03:00:00Z", "problems": ["hourly: retention 1 h, baseline 24 h"] }
}
```

`lastVerifiedGood` and `verifiedHistory` are written by `finalize` after a passed drill. `anomaly` is set by the
hourly `ladder_check`; while set, `anomaly.since` keeps `newestLocked` and `matchDrsPit` drills and the verified
mark to snapshots taken before that time. `clear_anomaly` moves it to `anomalyHistory` (ten newest). `ladder` is written by `ensure_ladder`
(`"assumed": true` when `ladder_check` took it from the policy for a host onboarded earlier); `ladderDrift` is
written and removed only by `ladder_check`.

`register_source` accepts these keys as settings, plus `allowInconsistentSnapshots`; any other key is refused. It also
takes `drop`, a list of derived keys to remove: only `consistencyGroup`, which `onboard.sh` drops when the host's
volumes are no longer in that group ([#252](https://github.com/varunrai/fsx-ontap-drs/issues/252)).
