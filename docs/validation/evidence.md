# Validation evidence

What was tested, what it found and what closed it. The solution was validated in a lab (two AWS accounts: drills,
a real recovery including a network partition with the old source still running, failback, iSCSI path loss and FSxN
HA failover) and again after the refactor (2026-11, four live runs). Every gap and bug found is fixed and has a
regression test. Open work is in [GitHub issues](https://github.com/varunrai/fsx-ontap-drs/issues). The detail behind
each safety control is in [safety-model.md](../safety-model.md) and [architecture.md](../architecture.md).

`G-` (gap), `T-` (test), `B-` (bug), `L-` (lab finding) and `F-` (post-refactor finding) are stable names. They
appear in code comments and in the other docs and are **lab-internal references, not tickets**. Paths below are as
they were at the time (`lambda/`, `terraform/`, `guest/` are now `src/orchestrator/`, `examples/lab/` and
`src/guest/`). Account and instance ids are placeholders.

## 1. Gaps

All are closed unless the last column says otherwise. "Lab" means proven in the lab; "unit" means built and
unit-tested only.

| ID | Gap | Closed by | Residual |
|----|-----|-----------|----------|
| G-01 | The DR instance logs in to **production** LUNs (the replica carries the source's iSCSI config) | Isolated SG at launch, reboot while isolated, unique IQN, `verify_sessions` gate (lab, 5 drills in 2 accounts; the early incident is L-17/L-18) | #22 |
| G-02 | No fencing of the old source | Fail closed unless `allowFenceStop`; IQN rotation (T-19) | #81 |
| G-03 | Same IQN on source and DR instance | Drill IQN, recovery IQN rotation (T-05, T-19b) | |
| G-04 | DRS replicates the iSCSI disks | Agent `--devices \\?\PhysicalDrive<n>`: one disk (T-02) | |
| G-05 | Wrong drill/recovery detection | Mode from `isDrill` plus `initiatedBy`, re-derived per step, fail closed (T-06) | |
| G-06 | Applications start before LUNs | Services restarted after attach (T-07) | Decide per workload |
| G-07 | Reachability of iSCSI, ONTAP management and SSM from the DR AZ | Route-table and NAT design (T-08) | #26 (L-3, L-33) |
| G-08 | Drill I/O load on production | QoS cap on clones (T-09) | Tune the cap |
| G-09 | Multi-volume crash consistency | Consistency-group snapshot, fail closed without one (T-10) | |
| G-10 | Windows disk state and drive letters | Online and writable, letters restored (T-11) | |
| G-11 | Drill identity conflicts (hostname, AD, DNS) | Isolated, iSCSI-only SG, DNS registration off (T-12) | #82 |
| G-12 | DRS point in time vs ONTAP snapshot | `snapshotSelection=matchDrsPit`, single-volume hosts (unit) | #80 |
| G-13 | ONTAP credential handling | Secret readable only by the Lambda (T-14) | #24, #83 |
| G-14 | Orphaned clones and snapshots | Teardown on termination plus a daily sweep (T-15) | |
| G-15 | FSxN capacity used by clones | Thin clones (T-16) | Monitor SSD and snapshot space |
| G-16 | MPIO during FSxN HA failover | ALUA failover, 0 errors (T-18) | |
| G-17 | DRS post-launch capabilities | SSM Command trigger instead of `DYNAMIC` (L-11) | |
| G-18 | Application-consistent snapshots | Out of scope: crash-consistent only | |
| G-19 | Failback | Reverse replication, boot disk only (T-21) | |
| G-20 | Region or FSxN-level failure | Out of scope: Multi-AZ covers AZ loss only | |
| G-21 | Concurrency, retries, idempotency | Retries exercised; a recovery ends a running drill (L-21) | |
| G-22 | Audit evidence | SNS plus CloudWatch logs | #27 |
| G-23 | Old source returns after failover | IQN rotation removes its LUN access (T-19c, T-20) | |
| G-24 | DR instance reboot loses disks | Persistent logins with the unique IQN (T-27) | |
| G-25 | One launch template for drill and recovery | Isolated SG at launch, Lambda opens the right SG after re-deriving mode | |
| G-26 | Post-launch permissions | Recovery profile may start only the attach Automation (L-27) | #80 |
| G-27 | Drill replica overwrites production state | No guest-written state; the Lambda writes the host record | |
| G-28 | Undocumented `DYNAMIC` value | Replaced by the trigger (L-11) | |
| G-29 | Account governance stops untagged instances | Tags managed in Terraform (`extra_tags`, L-20) | #25 |
| G-30 | Stale ONTAP sessions block recovery | Sessions of stopped hosts ignored (L-22, L-34) | |
| G-31 | Failback replicates the iSCSI LUNs | Reinstall the agent boot-disk-only before the failback launch (L-23) | |

## 2. Tests

Lab: ap-southeast-1, two accounts, 2026-11-14/15. ✅ passed in the lab, 🧪 unit-tested only, ⏳ never run.

| Test | What | Result and evidence |
|------|------|---------------------|
| T-00 | Unit tests, `terraform validate`, SSM documents render | ✅ |
| T-01 | Lab baseline | ✅ 2 LIFs, 4 sessions, 2 MPIO disks |
| T-02 | DRS replicates only the boot disk | ✅ 1 disk, also after 3 source reboots (each reboot is a ~8 min RESCAN, L-30) |
| T-03 | Drill never reaches production iSCSI | ✅ drills 5-7: only drill IQNs |
| T-04 | Replica with inherited persistent logins | ✅ cleared and rebooted while isolated (L-14, L-17) |
| T-05 | Drill IQN isolation | ✅ drill IQN only in the drill igroup; production igroup unchanged |
| T-06 | Mode detection | ✅ a/b detected; c: `ModeOverride=recovery` on a drill fails closed; d: a run against the production source fails closed and leaves it alone (B-22) |
| T-07 | Services restarted after attach | ✅ |
| T-08 | Network reachability | ✅ a/b; c: with the AZ-A subnet cut off, the DR side kept SSM, NAT and iSCSI, but the Lambda lost the ONTAP endpoint (L-33) |
| T-09 | Production impact of a drill | ✅ clone writes held at 50 MB/s; production -13 % IOPS, p99 +1.1 ms |
| T-10 | Multi-volume consistency | ✅ both clones end at the same sequence number; without a consistency group the drill fails closed |
| T-11 | Disk state and letters | ✅ |
| T-12 | Isolation and single launch template | ✅ isolated, then drill-iSCSI SG (drill) or production SG (recovery) |
| T-13 | Point-in-time matching | 🧪 needs a single-volume host |
| T-14 | No credentials on guests | ✅ secret absent from 79 SSM records and from guests |
| T-15 | Teardown and sweep | ✅ 6 teardowns, about 40 s each |
| T-16 | Capacity | ✅ a clone grew by exactly what was written |
| T-17 | DRS post-launch behaviour | ✅ a/b/d; ⏳ c (operator without `ssm:SendCommand`) |
| T-18 | MPIO under failure | ✅ a: active-path loss, ~34 s pause, no errors; b: node-by-node HA failover under 50 min of I/O, 0 errors |
| T-19 | Recovery: fail closed, fence, old source | ✅ a fail closed; b stop and rotate; c old source sees 0 LUNs |
| T-20 | AZ partition, source keeps running | ✅ fail closed while ONTAP listed its sessions (~12 min), then rotation without stopping it; after healing the old source sees 0 LUNs |
| T-21 | Failback to AZ-A | ✅ boot-disk-only reverse replication, then recovery launch |
| T-22 | Idempotency and retries | ✅ |
| T-23 | Audit evidence | partial: SNS and logs, no S3 report |
| T-27 | DR instance reboot | ✅ IQN, sessions, disks and letters return; the trigger does not re-run |
| T-28 | Network gate ordering | ✅ SG changes only after the identity phase |
| T-29 | Recovery while a drill runs | n/a: DRS terminates the drill (L-21) |

## 3. Bugs

All fixed with regression tests (Python or Pester) except where noted; the list is in the git history. One is
kept by name because code refers to it:

- **B-22** (High): the failure path contained any instance it could not classify. An AttachLuns run started by
  mistake for a production server failed `prepare`, and `finalize` then swapped that server's SGs to the isolated
  SG, which is a production outage. Containment now touches only DRS recovery instances
  (`test_failure_never_isolates_a_non_drs_instance`; live T-06d).

## 4. Lab findings

Each was fixed or documented. Lessons for operators are also in the [lab guide](../lab-guide.md#operational-notes).

| ID | Finding and what it taught |
|----|-----|
| L-1 | `aws_availability_zones` returns opted-in Local Zones first; filter by zone type |
| L-2 | The FSx API needs a `JunctionPath` for RW volumes even for SAN |
| L-3 | **Critical.** Inline `route` blocks in a route table make Terraform delete the routes Multi-AZ FSxN injects for its floating endpoints, so the Lambda loses the ONTAP management endpoint. Use `aws_route`, never inline routes |
| L-4 | Run Command exit code 3010 re-runs the step after the reboot (16 reboots). Reboot via the EC2 API and verify the boot time |
| L-5 | **Critical.** The ONTAP session field is `connections[].initiator_address.address`. Unit tests passed because fixtures encoded the same wrong assumption; fixtures now use real ONTAP shapes |
| L-6 | Agent `--devices` must be `\\?\PhysicalDrive<n>`; the other spelling replicated the boot disk twice |
| L-7 | Real LUN serials contain `?` and `/`; match them client-side (B-5) |
| L-8 | `Install-WindowsFeature Multipath-IO` takes 15-17 min on a fresh Windows Server 2022 image |
| L-9 | The account-wide DRS replication template can belong to someone else; update the per-server configuration instead |
| L-10 | Replication stalled `FAILED_TO_AUTHENTICATE_WITH_SERVICE` because the account's DRS service roles had been deleted; recreate them and re-run `initialize-service` |
| L-11 | The DRS `DYNAMIC` parameter value `InstanceId` is rejected at run time. The post-launch action is now an SSM Command trigger that reads its own instance id from IMDS |
| L-12 | `Start-SSMAutomationExecution -Parameter` throws on array values; pass a plain string |
| L-13 | `Get-IscsiSession.IsConnected` is false for live MPIO sessions; use `Get-IscsiConnection` |
| L-14 | The replica inherits the source's persistent iSCSI logins (the real G-01 vector); clear them while isolated |
| L-15 | ONTAP rejects `qos.policy` on FlexClone creation; create the clone, then PATCH the policy |
| L-16 | **High.** Deleted clones sit in the SVM recovery queue for 12 h and pin the parent snapshot; purge this drill's queue entries and delete CG snapshots through the CG API |
| L-17 | **Critical incident.** Drills 2 and 3 logged in to production LUNs as the production IQN: the kernel initiator takes over inherited logins at boot and keeps retrying them with the boot-time node name, which renaming the IQN or restarting MSiSCSI does not stop. Fix: the trigger removes inherited logins and reboots while isolated, `verify_sessions` gates disk work, failures re-isolate |
| L-18 | **Critical impact.** The dual mounts damaged NTFS on the lab production volumes (spot fix on D:, offline `chkdsk` on E:). G-01 is a data-loss risk, not a theoretical one |
| L-19 | Rebooting inside the Automation kills the waiting trigger and DRS reports FAILED; the reboot moved into the trigger |
| L-20 | A governance job stopped the untagged source overnight after a Terraform apply removed auto-added tags; DRS stalled. A stopped source looks like an outage, so replication alarms must page |
| L-21 | DRS allows one recovery instance per source server: starting a recovery terminates a running drill (its clones are torn down by the EventBridge teardown) |
| L-22 | ONTAP keeps a force-stopped host's sessions for over 10 min; sessions of a host EC2 reports stopped, terminated or missing are treated as stale and IQN rotation is the fence |
| L-23 | **High.** Failback reverse replication replicates every disk including the iSCSI LUNs, and removing disks through the API is silently ignored. Reinstall the agent on the recovery instance boot-disk-only and verify before launching |
| L-24 | DRS leaves resources outside Terraform (source server, replication and conversion SGs, recovery records, volumes and snapshots); the ONTAP consistency group can block FSx volume deletion. `lab-down` handles these |
| L-25 | `/cluster/nodes` returns no records on FSxN; node names come from LIF home nodes |
| L-26 | The initial sync is bound by the **source CPU** (agent compression), about 13 MB/s on a t3.large, not by the replication server. A smaller disk shortens it |
| L-27 | The trigger was denied `ssm:StartAutomationExecution`: SSM checks the definition, the document and the execution ARN, and all three must be allowed. IAM took about 5 min to take effect although the simulator said allowed |
| L-28 | DRS launched c5.xlarge, ignoring the source type; `configure-drs.sh` sets `InstanceType` |
| L-29 | A drill takes about 28 min: DRS conversion ~15, boot ~5, trigger with reboot ~5, attach ~2.5. About 85 % is DRS and Windows boot |
| L-30 | Every source reboot puts replication into `RESCAN` (~8 min for 35 GiB) and degrades RPO; schedule patch reboots outside drill windows |
| L-31 | The status page lags a path failure by about a minute, like L-22 |
| L-32 | Publishing the guest disk report inside attach added ~76 s; it is now a detached task |
| L-33 | **High.** With AZ-A cut off the Lambda could not reach the ONTAP management endpoint, which lives in FSxN's active AZ. ONTAP GETs now wait up to 150 s; writes never retry. If FSxN has not failed over, re-run the post-launch action after it has |
| L-34 | ONTAP keeps a partitioned but running host's sessions for ~12 min. Afterwards a recovery rotates the IQN without stopping it; stop the old source afterwards (the status page warns) |
| L-35 | `terraform apply -target=<lambda>` also applied its dependency, the FSx file system, and reverted a manual throughput change. Make manual changes through variables |

## 5. Post-refactor re-validation (2026-11)

Live runs of the refactored repository (module, `examples/lab`, `scripts/`), from a clean account state.

| Run | Covered | Result |
|-----|---------|--------|
| 1 | `lab-up`, `onboard`, drill, real recovery (first attempt failed closed as designed, passed after `allowFenceStop`), `lab-down` | Core path passed; found F-1 to F-5 |
| 2 | Same, on the final code after the fixes | All fixes confirmed live |
| 3 | Hosted status page on a lab | Pass: routes, redaction, structure, timing (cold 5-7 s, cached 0.04 s) |
| 4 | Which ONTAP roles work on FSx for ONTAP, plus the status Lambda with that user | Findings below |
| 5 | Scoped `ec2:CreateTags` (#52a) on a live drill | Pass: both tags written, nothing denied. The recovery instance carries `AWSElasticDisasterRecoveryManaged`; its primary ENI carries no tags |

| ID | Finding | Status |
|----|---------|--------|
| F-1 | Preflight could not read LUN mappings or volume layout from real ONTAP; hermetic tests never exercised that path | Fixed (#41), confirmed live in run 2 |
| F-2 | `onboard` did not set the `drs-fsxn:host` tag the fencing stop needs | Fixed (#41, #42); the set-when-missing branch is covered by hermetic tests only |
| F-3 | `lab-down` did not remove DRS's default replication-server security group, so the VPC delete failed | Fixed (#40), confirmed live |
| F-4 | After a failed destroy the leftover listing was skipped for lack of a Region | Fixed (#40), confirmed live |
| F-5 | `lab-down` does not delete DRS snapshots by design | Fixed (#40): exact snapshots deleted, `--purge-orphan-snapshots` for the rest |
| F-6 | The status page had not been exercised against a live lab | Closed by run 3; failover, large clusters and other FSxN versions still untested |
| F-7 | The drill QoS cap was not confirmed after the refactor | Not covered |
| F-8 | A real recovery needs `allowFenceStop=true` beforehand | Documented (#43), confirmed live |
| F-9 | One DRS-tagged EBS volume stayed `available` after teardown | Not a defect: DRS removes it itself after a delay; `lab-down --purge-orphan-volumes` (#51) deletes unattached ones under the snapshot-purge guard |
| F-10 | The trigger guard, mode override and igroup checks passed on real runs, but no live test tried to make them refuse | Partly covered (run 6, #70): `prepare` on a non-DRS instance (auto and both overrides), `open_network`/`verify_sessions` on a source, an invalid override and a contradicting override on a live drill were all refused (FailClosed) and changed nothing. The two igroup refusals (foreign initiator in a drill igroup; drill IQN in another igroup) were not run live: they need ONTAP write access, and the management endpoint is not reachable from the hosts. Unit-tested only |
| F-11 | `ModifyNetworkInterfaceAttribute` unrestricted, `CreateTags` limited by key only, igroup rotation read-then-write | Mitigated (#52): `CreateTags` is scoped to DRS-managed instances; the ENI carries no tags, so `ModifyNetworkInterfaceAttribute` cannot be tag-scoped; rotation re-checks before and after each add and rolls back on a concurrent writer. ONTAP REST has no atomic compare-and-set, so a very small window remains and the post-rotation check catches it |

Run 3 and 4 details worth keeping:

- On FSx for ONTAP `fsxadmin` cannot create custom roles or cluster-level `readonly` users (403). It can create
  SVM-owned users (`vsadmin`, `vsadmin-readonly`) and cluster-level users with the built-in `fsxadmin-readonly`
  role. The status page uses `fsxadmin-readonly` on the cluster endpoint; `vsadmin-readonly` on the SVM endpoint
  is the alternative (`status_ontap_host`).
- The orchestrator stays on `fsxadmin`: a real drill as `vsadmin` failed closed at `GET /storage/qos/policies`
  (403), was contained, and left no drill volumes or igroups.
- The FSx admin password can change outside Terraform; the secret must then hold the current password, or the
  orchestrator gets 401.
- The source instance cannot reach the ONTAP management endpoint by default, so creating an ONTAP user from it
  needs a temporary security-group rule.
- Not tested: behaviour during an FSxN failover, the 10 s per-attempt ONTAP timeout on large clusters, other
  FSxN versions, rendering in a browser.
