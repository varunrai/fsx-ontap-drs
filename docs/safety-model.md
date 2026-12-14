# Safety model

A DRS launch does not know whether it is a drill or a real recovery, and the replica of C: carries the source
server's iSCSI configuration. The design therefore treats every launched instance as dangerous until proven
otherwise. The orchestrator **fails closed**: when a signal is missing or contradictory, it isolates the instance
and fails the action rather than guess.

IDs such as [G-01](validation/evidence.md#g-01), [L-17](validation/evidence.md#l-17) and [T-19](validation/evidence.md#t-19) refer to the lab evidence in [validation/evidence.md](./validation/evidence.md).

> **Do not modify or skip the reboot-while-isolated step of the post-launch trigger ([L-17](validation/evidence.md#l-17), [L-18](validation/evidence.md#l-18)).**
> Any change to it needs a test that proves a drill still cannot reach production.
> A source converted to boot login (`onboard.sh --boot-login`) keeps no saved logins, so the step finds nothing to
> remove and does not reboot. The startup task's instance-ID check then carries the same weight: a copy must never
> log in. Treat any change to `Invoke-FsxnBootLogin` or `Test-FsxnBootLoginAllowed` like a change to the fencing.

## Layers

| Layer | Control | Protects against |
|---|---|---|
| Network | Every DRS-launched instance boots in an **isolated security group** (HTTPS only). The trigger refuses to run outside it, removes inherited persistent iSCSI logins and **reboots while isolated**. iSCSI is opened only after the guest has its unique IQN. | The replica logging in to production at boot ([G-01](validation/evidence.md#g-01)), a drill reaching AD or applications ([G-11](validation/evidence.md#g-11)), one launch template serving both modes ([G-25](validation/evidence.md#g-25)) |
| Boot login (optional, [#153](https://github.com/varunrai/fsx-ontap-drs/issues/153)) | The source logs in from a SYSTEM startup task, without persistence, only when the IMDS instance ID equals the one in `C:\ProgramData\FsxnDr\boot-login.json`; no saved logins. A recovered server rewrites the file with its own instance ID during the attach. | A copy booting with logins it inherited, without the reboot while isolated |
| Identity | Unique IQN per instance: `...:drill-<id>` (drill igroup only) or `...:<host>-<id>` (recovery) | The same IQN on source and replica ([G-03](validation/evidence.md#g-03)) |
| ONTAP fence | Recovery **rotates** the production igroup initiator: add the new IQN, force-remove the old one | The old source returning after a partition ([G-23](validation/evidence.md#g-23)), live sessions from the old source ([G-02](validation/evidence.md#g-02)) |
| Decision | Mode comes from two DRS signals, re-derived at every privileged step (see below) | Wrong mode ([G-05](validation/evidence.md#g-05)) |
| Gate and containment | `verify_sessions` after login (before any disk work) and a `finalize` re-check. An unexpected IQN re-isolates the instance and fails the action. Every failed drill is re-isolated. Re-isolation puts the isolated security groups on every network interface and ends the instance's iSCSI sessions on ONTAP, because a security group change leaves open connections up ([#276](https://github.com/varunrai/fsx-ontap-drs/issues/276)). | Anything the layers above missed |
| Restore points ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)) | Locked ONTAP snapshots on the production volumes ([ladder](./onboarding.md#ladder)). Every lock the code sets or extends is clipped to `LOCK_MAX_HOURS` (lab: 3 h). Locks are only ever extended, never shortened, and the Lambda never deletes a locked snapshot or one whose lock it cannot read. Only a host whose LUNs are in one volume has them: ONTAP cannot lock snapshots on consistency-group members ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)). Drills clone a locked snapshot by default; a passed drill marks it `lastVerifiedGood`; the daily sweep alerts when that point is missing or its lock is ending. An hourly `ladder_check` freezes it when snapshot space grows suspiciously fast (anomaly), and alerts when the ladder itself is weakened, detached or stalled (`ladderDrift`, [#202](https://github.com/varunrai/fsx-ontap-drs/issues/202)). [How the ladder works](./architecture.md#locked-restore-points-the-ladder). | A corrupted or encrypted production LUN replacing every restore point; an operator or compromised credential deleting snapshots |
| Ownership | Only the Lambda modifies ONTAP or the host record. Its changes to production objects are named ones: the recovery's IQN rotation in the production igroups, the ladder's snapshot policy and locking on a host's volume (`ensure_ladder`, never shortened), and the operator-started `restore_luns`. Every other destructive ONTAP operation (teardown, sweep) touches only `drl_*` FlexClones and snapshots that carry the marker comment. | Teardown touching production ([G-14](validation/evidence.md#g-14)) |

Also: drill clones are capped by a QoS policy so a drill cannot starve production ([G-08](validation/evidence.md#g-08)), and the DRS agent
replicates only the boot disk and does not adopt disks attached later: `autoReplicateNewDisks` is off per source server ([G-04](validation/evidence.md#g-04), [L-36](validation/evidence.md#l-36)).

## Mode detection

1. `drs:DescribeRecoveryInstances` gives `isDrill`, `jobID`, `sourceServerID` and the point-in-time snapshot.
2. `drs:DescribeJobs` gives `initiatedBy`.
3. The `ModeOverride` Automation parameter (break-glass) applies only when a signal is unavailable. An override
   that contradicts a signal that is available fails.

| Signals | Mode |
|---|---|
| `isDrill=true` and `START_DRILL` | drill |
| `isDrill=false` and `START_RECOVERY` or `FAILBACK` | recovery |
| `DIAGNOSTIC` | noop |
| anything else | **fail closed** |

## Fail-closed rules

- **Unknown or contradictory mode:** nothing is attached, the instance stays isolated, and DRS marks the
  launch action failed.
- **A source server of another instance with the same short name** ([#318](https://github.com/varunrai/fsx-ontap-drs/issues/318)).
  The host record is found by the short hostname, so `app01.dev` and `app01.prod` share one. A launch whose source
  server replicates an instance that is not the record's `instanceId`, its `previousInstanceId` or the
  `sourceInstanceId` a recovery recorded fails closed before anything changes. (DRS keeps replicating the original
  server after a recovery, so a second recovery launches from an instance two owners back; lab run 12.) A host whose server was rebuilt is registered again with `onboard.sh`. The scripts that
  look up a source server by hostname refuse to pick one of several and narrow them by the instance ID.
- **A drill or a second recovery of a recovered host.** DRS keeps one launched instance per source server and
  terminates it when it launches the next drill or recovery for that server. After a real recovery that instance
  runs production: in lab run 12 a drill started after a recovery made DRS terminate the recovered server, before
  any orchestrator step ran. `drs-test.sh drill` refuses while the server has a live instance of a real recovery,
  and `drs-test.sh recovery` needs `CONFIRM_REPLACE=yes` to replace it; the status page shows no drill check until
  failback. The DRS console and API have no such check: fail back before the next drill.
- **Several volumes without an ONTAP consistency group:** a drill does not start ([G-09](validation/evidence.md#g-09)), and `register_source`
  rejects the host. The host-record setting `allowInconsistentSnapshots` turns this off; it makes the clones
  crash-inconsistent across volumes, so do not set it unless you accept that.
- **Recovery while the old source is running with live sessions:** fails closed unless `allowFenceStop` is true,
  either in the host record or as the `AllowFenceStop` Automation parameter (an explicit value wins; `default`
  defers to the host record). When it is true, the old source is force-stopped before the IQN is rotated.
  - IAM allows that stop only on instances tagged `drs-fsxn:host` (any value; by convention the upper-case short
    host name). `scripts/onboard.sh` sets the tag ([onboarding](./onboarding.md#prerequisites)).
  - Without the tag the stop is denied, Prepare fails closed with a "FAILED CLOSED" SNS notification, and DRS
    marks the action failed. Production is unchanged and the recovery instance stays isolated, but the recovery
    does not complete.
  - If the old source is already stopped or has no sessions, the recovery proceeds without a stop and the IQN
    rotation still fences it. Sessions of an instance EC2 reports as stopped or terminated are stale ([L-22](validation/evidence.md#l-22)).
- **No locked restore point for the drill's selection** (`newestLocked`, `matchDrsPit`; for `lastVerifiedGood`: no
  recorded point, it is gone from a volume, its lock has run out, or it is not older than an anomaly's `since`,
  [#275](https://github.com/varunrai/fsx-ontap-drs/issues/275)): the drill does not start and nothing is cloned. Several volumes fail closed for these selections, with or without
  a consistency group: ONTAP cannot lock snapshots on a volume that belongs to a consistency group ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)), so such a host has no locked restore points, and `register_source` accepts it
  only with `snapshotSelection=latest`. An `anomaly.since` that
  cannot be read, or has no time zone, fails closed.
- **Restoring LUNs from a snapshot** (`restore_luns`, [#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)) is
  operator-started only (`scripts/restore-lun.sh`); nothing calls it automatically. Before any write it refuses
  unless `confirmHostname` names the host, the host's instance is `stopped`, the snapshot is on every volume (for
  several volumes: taken by the consistency group, which holds all of them), every igroup that maps the host's LUNs
  holds the host's IQN and nothing else, and no machine other than the stopped host holds a session as that IQN. While the host has an
  anomaly, the snapshot must also have been taken before `anomaly.since` by ONTAP's `create_time`
  ([#274](https://github.com/varunrai/fsx-ontap-drs/issues/274)): without `snapshot` the restore uses the newest
  verified point (`lastVerifiedGood`, then `verifiedHistory`) that is older and on every volume, and a named snapshot
  that is not older is refused. `allowAfterAnomaly` lifts this for an operator who checked the snapshot. The igroups are read
  from the LUN maps of each LUN, so a second igroup that maps a LUN to another initiator also refuses the restore, as
  it refuses a recovery before anything is changed ([#278](https://github.com/varunrai/fsx-ontap-drs/issues/278)).
  It then takes the
  LUNs offline, keeps the current state as an unlocked `pre_restore_<epoch>` snapshot (read back on every volume
  before any overwrite), restores each LUN with single-file SnapRestore, which keeps every newer snapshot, and brings
  it online; volume SnapRestore is never used. A failure leaves the remaining LUNs offline. It never starts the host.
- **Anomaly freeze** ([#187](https://github.com/varunrai/fsx-ontap-drs/issues/187)). Every hour `ladder_check`
  samples each protected volume's snapshot space (`<prefix>/ladder/<volume>`). Growth of `ANOMALY_GROWTH_PCT`
  (default 20) percent of the volume per hour or more, the pattern of a ransomware rewrite, sets
  `anomaly = {since, volume, signal, pct}` on the host record, where `since` is the previous sample. It then extends
  the lock of the newest verified point taken before `since` by `VERIFIED_LOCK_HOURS` (capped): `lastVerifiedGood`,
  or an older entry of `verifiedHistory` when `lastVerifiedGood` is not older than `since`. Then it sends
  `DRS-FSxN ANOMALY <host>`. While it is set, drills of every locked selection and the verified mark only use
  snapshots taken strictly before `since`, and the status page shows the host as drift. The freeze does not move
  `lastVerifiedGood`, so it can still name a snapshot not older than `since`: a `lastVerifiedGood` drill then fails
  closed, and a restore skips it (above). A later hit never moves `since`. Only an operator clears it, with `clear_anomaly` (`confirmHostname` and a
  reason, kept in `anomalyHistory`).
  - **This is the "pause" of #180.** Snapshots and backups never overwrite an older point, so nothing is copied over
    the good copy. The risk is that good points age out, and the freeze prevents that.
  - **The AWS Backup plan is not disabled.** Later points are still useful for forensics.
  - **A first sample never alerts, and shrinking is not growth** (the ladder deleting expired snapshots).
  - **One sample per volume per run.** A volume shared by several hosts is sampled once, and every host using it gets
    the anomaly. A run less than 45 minutes after the last sample (a re-delivered event, a Lambda retry) neither
    compares nor moves the sample. A comparison over more than 2 hours (missed runs) is listed under `gaps` in the
    "ladder check needs attention" message, because the averaged rate can hide a burst.
  - **A restore takes a new sample.** `pre_restore_*` keeps the replaced blocks, which would otherwise read as fast
    growth the next hour.
  - **An error never loses a hit.** The anomaly is written before the freeze. A freeze that fails stays
    `frozen: false` and is retried every hour, and only once it succeeds. A hit whose host record could not be
    written is kept as `pending` in the volume's sample and raised again on the next run. Once it is recorded, the
    pending hit is dropped from the sample, so it never comes back after `clear_anomaly`.
  - **Writers of the host record re-read it just before writing and change only their own keys**, so a drill
    finishing or a recovery at the same moment cannot undo an anomaly. A verified mark is refused if an anomaly
    appeared while the drill finished.
  - **`lab-down.sh` disables the hourly rule** before it waits out the locks, so an anomaly cannot extend one
    during the teardown.
- **Ladder drift** ([#202](https://github.com/varunrai/fsx-ontap-drs/issues/202)). The same hourly run compares the
  policy, the volume and its newest ladder snapshot with the host's `ladder` baseline
  ([checks](./architecture.md#drift-check-202)). Drift is recorded in `ladderDrift` and alerted once until it changes
  or is gone. It never repairs, freezes or blocks anything: existing locks are untouched. A failed read leaves
  `ladderDrift` as it was (no false clear).
- **`verify_sessions` sees an IQN other than the assigned one:** the instance is re-isolated and the action fails.
- **After a failure** a drill is always re-isolated. A recovery is re-isolated when a session uses an IQN other than
  its assigned one, and also when that cannot be checked: its host or host record cannot be read, or ONTAP cannot
  be reached ([#277](https://github.com/varunrai/fsx-ontap-drs/issues/277)). If the containment itself fails, the
  notification still goes out and says so, and the action fails.
- **Re-isolation ends the live sessions too** ([#276](https://github.com/varunrai/fsx-ontap-drs/issues/276)). The
  iSCSI rules reference security groups, so their connections are tracked, and EC2 does not interrupt a tracked
  connection when the groups change. After the swap, which covers every network interface, the Lambda shuts down the
  sessions of the instance's own drill or recovery IQN on ONTAP; the new groups keep it from logging back in. It never
  shuts down sessions of another IQN (a G-01 violation, such as the production IQN), because that would also end the
  real owner's sessions: the instance is force-stopped instead, as it is when its sessions are still there after the
  shutdown. When ONTAP cannot be reached the notification says the sessions were not cut. No isolated security group
  configured is an error, not a silent "CONTAINED".
- **A failure only ever isolates DRS recovery instances.** Calls for a source or production instance are rejected
  ([B-22](validation/evidence.md#b-22)). One deliberate exception: if the DRS lookup itself fails (throttling, an outage), the instance is
  treated as possibly ours and isolated, because isolation is the fail-safe direction. A production instance
  passed to AttachLuns during a DRS API outage can therefore be isolated.
- **ONTAP GET requests wait up to 150 s** for the management endpoint, which follows FSxN's active AZ ([L-33](validation/evidence.md#l-33)).
  Write requests never retry. After a GET waited the full time in vain, the same client fails further requests at
  once for the next 150 s instead of waiting again, and the hourly `sweep` and `ladder_check` start a file system
  only with at least 180 s of the invocation left; the ones skipped are alerted
  ([#290](https://github.com/varunrai/fsx-ontap-drs/issues/290)). One unreachable file system therefore costs about
  one wait, and the others are still checked.

## IAM limits

The Lambda role is limited with one gap. `ec2:CreateTags` is restricted to the tag keys `drs-fsxn:mode` and
`drs-fsxn:host` and to instances that carry `AWSElasticDisasterRecoveryManaged=drs.amazonaws.com`, so the role
cannot put `drs-fsxn:host` on an ordinary instance (verified live, [#52](https://github.com/varunrai/fsx-ontap-drs/issues/52)).
`ec2:ModifyNetworkInterfaceAttribute` cannot be limited by tag, because a recovery instance's network interface
carries no tags (verified). It stays on all resources, and the [B-22](validation/evidence.md#b-22) rule above is enforced by code, not by IAM.

The recovery role (drill and recovery instances) may start the attach Automation, which IAM cannot limit to the
instance itself or to default parameters. `prepare` therefore reads who started the run (`ExecutedBy`): a run started
by the recovery role must be for that same instance (the role session name is the instance ID) and must leave
`ModeOverride` and `AllowFenceStop` at their defaults, or it fails closed before anything changes
([#316](https://github.com/varunrai/fsx-ontap-drs/issues/316)). An operator, or the Lambda's early trigger, is not
limited. The recovery role is also denied every read of the host records, which `AmazonSSMManagedInstanceCore` would
otherwise allow. The `ExecutedBy` format for an instance-profile session is taken from the AWS documentation and has
not been confirmed in the lab yet.

Defense in depth that is **not yet implemented** (CHAP for production initiators, a narrower orchestrator ONTAP
role) is listed in [SECURITY.md](../SECURITY.md).
