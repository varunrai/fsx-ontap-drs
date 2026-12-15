# Validation evidence

What was tested, what it found and what closed it. The solution was validated in a lab (two AWS accounts: drills,
a real recovery including a network partition with the old source still running, failback, iSCSI path loss and FSxN
HA failover), again after the refactor (2026-11, the live runs listed in section 5), for the locked restore points
and the AWS Backup copy (2026-12, section 6), for several file systems and SVMs on one orchestrator (2026-12,
section 7), for DRS's OPTIMAL launch mode and the run 10 follow-ups (2026-12, section 8) and for the 2026-12 review fixes
live and the fixes they led to (2026-12, section 9). Each finding's row
says whether it was fixed (with a regression test), documented or left open, and the gaps' last column links the
issues that remain. What a run did not cover is listed at the end of its section. Open work is in [GitHub issues](https://github.com/varunrai/fsx-ontap-drs/issues). The detail behind
each safety control is in [safety-model.md](../safety-model.md) and [architecture.md](../architecture.md).

`G-` (gap), `T-` (test), `B-` (bug), `L-` (lab finding), `F-` (post-refactor finding), `R-` and `R-F` (restore-point
tests and findings, section 6), `M-` and `M-F` (several file systems, section 7), `N-` (OPTIMAL launches,
section 8) and `O-` (the review fixes live, section 9) are stable names. They appear in code comments and in the other docs and are **lab-internal references,
not tickets**. Paths below are as
they were at the time (`lambda/`, `terraform/`, `guest/` are now `src/orchestrator/`, `examples/lab/` and
`src/guest/`). Account and instance ids are placeholders.

## 1. Gaps

All are closed unless the last column says otherwise. "Lab" means proven in the lab; "unit" means built and
unit-tested only.

| ID | Gap | Closed by | Residual |
|----|-----|-----------|----------|
| <a id="g-01"></a>G-01 | The DR instance logs in to **production** LUNs (the replica carries the source's iSCSI config) | Isolated SG at launch, reboot while isolated, unique IQN, `verify_sessions` gate (lab, 5 drills in 2 accounts; the early incident is [L-17](#l-17)/[L-18](#l-18)) | [#22](https://github.com/varunrai/fsx-ontap-drs/issues/22) |
| <a id="g-02"></a>G-02 | No fencing of the old source | Fail closed unless `allowFenceStop`; IQN rotation ([T-19](#t-19)) | [#81](https://github.com/varunrai/fsx-ontap-drs/issues/81) |
| <a id="g-03"></a>G-03 | Same IQN on source and DR instance | Drill IQN, recovery IQN rotation ([T-05](#t-05), [T-19b](#t-19)) | |
| <a id="g-04"></a>G-04 | DRS replicates the iSCSI disks | Agent `--devices \\?\PhysicalDrive<n>`: one disk ([T-02](#t-02)). That choice is made only at install: with `autoReplicateNewDisks` on, disks attached later are adopted too, so it is turned off per source server ([L-36](#l-36)) | |
| <a id="g-05"></a>G-05 | Wrong drill/recovery detection | Mode from `isDrill` plus `initiatedBy`, re-derived per step, fail closed ([T-06](#t-06)) | |
| <a id="g-06"></a>G-06 | Applications start before LUNs | Services restarted after attach ([T-07](#t-07)) | Decide per workload |
| <a id="g-07"></a>G-07 | Reachability of iSCSI, ONTAP management and SSM from the DR AZ | Route-table and NAT design ([T-08](#t-08)) | [#26](https://github.com/varunrai/fsx-ontap-drs/issues/26) ([L-3](#l-3), [L-33](#l-33)) |
| <a id="g-08"></a>G-08 | Drill I/O load on production | QoS cap on clones ([T-09](#t-09)) | Tune the cap |
| <a id="g-09"></a>G-09 | Multi-volume crash consistency | Consistency-group snapshot, fail closed without one ([T-10](#t-10)) | |
| <a id="g-10"></a>G-10 | Windows disk state and drive letters | Online and writable, letters restored ([T-11](#t-11)) | |
| <a id="g-11"></a>G-11 | Drill identity conflicts (hostname, AD, DNS) | Isolated, iSCSI-only SG, DNS registration off ([T-12](#t-12)) | [#82](https://github.com/varunrai/fsx-ontap-drs/issues/82) |
| <a id="g-12"></a>G-12 | DRS point in time vs ONTAP snapshot | `snapshotSelection=matchDrsPit`, single-volume hosts (lab, [R-05](#r-05)) | Multi-volume hosts use `latest` ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)) |
| <a id="g-13"></a>G-13 | ONTAP credential handling | Secret readable only by the Lambda ([T-14](#t-14)) | [#24](https://github.com/varunrai/fsx-ontap-drs/issues/24), [#83](https://github.com/varunrai/fsx-ontap-drs/issues/83) |
| <a id="g-14"></a>G-14 | Orphaned clones and snapshots | Teardown on termination plus a daily sweep ([T-15](#t-15)) | |
| <a id="g-15"></a>G-15 | FSxN capacity used by clones | Thin clones ([T-16](#t-16)) | Monitor SSD and snapshot space |
| <a id="g-16"></a>G-16 | MPIO during FSxN HA failover | ALUA failover, 0 errors ([T-18](#t-18)) | |
| <a id="g-17"></a>G-17 | DRS post-launch capabilities | SSM Command trigger instead of `DYNAMIC` ([L-11](#l-11)) | |
| <a id="g-18"></a>G-18 | Application-consistent snapshots | Out of scope: crash-consistent only | |
| <a id="g-19"></a>G-19 | Failback | Reverse replication, boot disk only ([T-21](#t-21)) | |
| <a id="g-20"></a>G-20 | Region or FSxN-level failure | Out of scope by decision: Multi-AZ covers AZ loss only; cross-Region DR is future work | [#180](https://github.com/varunrai/fsx-ontap-drs/issues/180) |
| <a id="g-21"></a>G-21 | Concurrency, retries, idempotency | Retries exercised; a recovery ends a running drill ([L-21](#l-21)) | |
| <a id="g-22"></a>G-22 | Audit evidence | SNS plus CloudWatch logs | [#27](https://github.com/varunrai/fsx-ontap-drs/issues/27) |
| <a id="g-23"></a>G-23 | Old source returns after failover | IQN rotation removes its LUN access ([T-19c](#t-19), [T-20](#t-20)) | |
| <a id="g-24"></a>G-24 | DR instance reboot loses disks | Persistent logins with the unique IQN ([T-27](#t-27)) | |
| <a id="g-25"></a>G-25 | One launch template for drill and recovery | Isolated SG at launch, Lambda opens the right SG after re-deriving mode | |
| <a id="g-26"></a>G-26 | Post-launch permissions | Recovery profile may start only the attach Automation ([L-27](#l-27)) | [#80](https://github.com/varunrai/fsx-ontap-drs/issues/80) |
| <a id="g-27"></a>G-27 | Drill replica overwrites production state | No guest-written state; the Lambda writes the host record | |
| <a id="g-28"></a>G-28 | Undocumented `DYNAMIC` value | Replaced by the trigger ([L-11](#l-11)) | |
| <a id="g-29"></a>G-29 | Account governance stops untagged instances | Tags managed in Terraform (`extra_tags`, [L-20](#l-20)) | [#25](https://github.com/varunrai/fsx-ontap-drs/issues/25) |
| <a id="g-30"></a>G-30 | Stale ONTAP sessions block recovery | Sessions of stopped hosts ignored ([L-22](#l-22), [L-34](#l-34)) | |
| <a id="g-31"></a>G-31 | Failback replicates the iSCSI LUNs | Reinstall the agent boot-disk-only before the failback launch ([L-23](#l-23)) | |
| <a id="g-32"></a>G-32 | A weakened or detached snapshot ladder goes unnoticed ([R-F3](#r-f3)) | Hourly drift check against the host's baseline, alert and status page (unit) | Lab check in [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205) |

## 2. Tests

Lab: ap-southeast-1, two accounts, 2026-11-14/15. ✅ passed in the lab, 🧪 unit-tested only, ⏳ never run.

| Test | What | Result and evidence |
|------|------|---------------------|
| <a id="t-00"></a>T-00 | Unit tests, `terraform validate`, SSM documents render | ✅ |
| <a id="t-01"></a>T-01 | Lab baseline | ✅ 2 LIFs, 4 sessions, 2 MPIO disks |
| <a id="t-02"></a>T-02 | DRS replicates only the boot disk | ✅ 1 disk, also after 3 source reboots (each reboot is a ~8 min RESCAN, [L-30](#l-30)) |
| <a id="t-03"></a>T-03 | Drill never reaches production iSCSI | ✅ drills 5-7: only drill IQNs |
| <a id="t-04"></a>T-04 | Replica with inherited persistent logins | ✅ cleared and rebooted while isolated ([L-14](#l-14), [L-17](#l-17)) |
| <a id="t-05"></a>T-05 | Drill IQN isolation | ✅ drill IQN only in the drill igroup; production igroup unchanged |
| <a id="t-06"></a>T-06 | Mode detection | ✅ a/b detected; c: `ModeOverride=recovery` on a drill fails closed; d: a run against the production source fails closed and leaves it alone ([B-22](#b-22)) |
| <a id="t-07"></a>T-07 | Services restarted after attach | ✅ |
| <a id="t-08"></a>T-08 | Network reachability | ✅ a/b; c: with the AZ-A subnet cut off, the DR side kept SSM, NAT and iSCSI, but the Lambda lost the ONTAP endpoint ([L-33](#l-33)) |
| <a id="t-09"></a>T-09 | Production impact of a drill | ✅ clone writes held at 50 MB/s; production -13 % IOPS, p99 +1.1 ms |
| <a id="t-10"></a>T-10 | Multi-volume consistency | ✅ both clones end at the same sequence number; without a consistency group the drill fails closed |
| <a id="t-11"></a>T-11 | Disk state and letters | ✅ |
| <a id="t-12"></a>T-12 | Isolation and single launch template | ✅ isolated, then drill-iSCSI SG (drill) or production SG (recovery) |
| <a id="t-13"></a>T-13 | Point-in-time matching | ✅ lab run 9 (2026-12): a `matchDrsPit` drill under an anomaly cloned the newest locked snapshot from before it ([R-05](#r-05)) |
| <a id="t-14"></a>T-14 | No credentials on guests | ✅ secret absent from 79 SSM records and from guests |
| <a id="t-15"></a>T-15 | Teardown and sweep | ✅ 6 teardowns, about 40 s each |
| <a id="t-16"></a>T-16 | Capacity | ✅ a clone grew by exactly what was written |
| <a id="t-17"></a>T-17 | DRS post-launch behaviour | ✅ a/b/d; ✅ c ([run 13](#p-a3)) |
| <a id="t-18"></a>T-18 | MPIO under failure | ✅ a: active-path loss, ~34 s pause, no errors; b: node-by-node HA failover under 50 min of I/O, 0 errors |
| <a id="t-19"></a>T-19 | Recovery: fail closed, fence, old source | ✅ a fail closed; b stop and rotate; c old source sees 0 LUNs |
| <a id="t-20"></a>T-20 | AZ partition, source keeps running | ✅ fail closed while ONTAP listed its sessions (~12 min), then rotation without stopping it; after healing the old source sees 0 LUNs |
| <a id="t-21"></a>T-21 | Failback to AZ-A | ✅ boot-disk-only reverse replication, then recovery launch |
| <a id="t-22"></a>T-22 | Idempotency and retries | ✅ |
| <a id="t-23"></a>T-23 | Audit evidence | partial: SNS and logs, no S3 report |
| <a id="t-27"></a>T-27 | DR instance reboot | ✅ IQN, sessions, disks and letters return; the trigger does not re-run |
| <a id="t-28"></a>T-28 | Network gate ordering | ✅ SG changes only after the identity phase |
| <a id="t-29"></a>T-29 | Recovery while a drill runs | n/a: DRS terminates the drill ([L-21](#l-21)) |

## 3. Bugs

All fixed with regression tests (Python or Pester) except where noted; the list is in the git history. One is
kept by name because code refers to it:

- <a id="b-22"></a>**B-22** (High): the failure path contained any instance it could not classify. An AttachLuns run started by
  mistake for a production server failed `prepare`, and `finalize` then swapped that server's SGs to the isolated
  SG, which is a production outage. Containment now touches only DRS recovery instances
  (`test_failure_never_isolates_a_non_drs_instance`; live [T-06d](#t-06)).

## 4. Lab findings

Each was fixed or documented. Lessons for operators are also in the [lab guide](../lab-guide.md#operational-notes).

| ID | Finding and what it taught |
|----|-----|
| <a id="l-1"></a>L-1 | `aws_availability_zones` returns opted-in Local Zones first; filter by zone type |
| <a id="l-2"></a>L-2 | The FSx API needs a `JunctionPath` for RW volumes even for SAN |
| <a id="l-3"></a>L-3 | **Critical.** Inline `route` blocks in a route table make Terraform delete the routes Multi-AZ FSxN injects for its floating endpoints, so the Lambda loses the ONTAP management endpoint. Use `aws_route`, never inline routes |
| <a id="l-4"></a>L-4 | Run Command exit code 3010 re-runs the step after the reboot (16 reboots). Reboot via the EC2 API and verify the boot time |
| <a id="l-5"></a>L-5 | **Critical.** The ONTAP session field is `connections[].initiator_address.address`. Unit tests passed because fixtures encoded the same wrong assumption; fixtures now use real ONTAP shapes |
| <a id="l-6"></a>L-6 | Agent `--devices` must be `\\?\PhysicalDrive<n>`; the other spelling replicated the boot disk twice |
| <a id="l-7"></a>L-7 | Real LUN serials contain `?` and `/`; match them client-side (B-5) |
| <a id="l-8"></a>L-8 | `Install-WindowsFeature Multipath-IO` takes 15-17 min on a fresh Windows Server 2022 image |
| <a id="l-9"></a>L-9 | The account-wide DRS replication template can belong to someone else; update the per-server configuration instead |
| <a id="l-10"></a>L-10 | Replication stalled `FAILED_TO_AUTHENTICATE_WITH_SERVICE` because the account's DRS service roles had been deleted; recreate them and re-run `initialize-service` |
| <a id="l-11"></a>L-11 | The DRS `DYNAMIC` parameter value `InstanceId` is rejected at run time. The post-launch action is now an SSM Command trigger that reads its own instance id from IMDS |
| <a id="l-12"></a>L-12 | `Start-SSMAutomationExecution -Parameter` throws on array values; pass a plain string |
| <a id="l-13"></a>L-13 | `Get-IscsiSession.IsConnected` is false for live MPIO sessions; use `Get-IscsiConnection` |
| <a id="l-14"></a>L-14 | The replica inherits the source's persistent iSCSI logins (the real [G-01](#g-01) vector); clear them while isolated |
| <a id="l-15"></a>L-15 | ONTAP rejects `qos.policy` on FlexClone creation; create the clone, then PATCH the policy |
| <a id="l-16"></a>L-16 | **High.** Deleted clones sit in the SVM recovery queue for 12 h and pin the parent snapshot; purge this drill's queue entries and delete CG snapshots through the CG API |
| <a id="l-17"></a>L-17 | **Critical incident.** Drills 2 and 3 logged in to production LUNs as the production IQN: the kernel initiator takes over inherited logins at boot and keeps retrying them with the boot-time node name, which renaming the IQN or restarting MSiSCSI does not stop. Fix: the trigger removes inherited logins and reboots while isolated, `verify_sessions` gates disk work, failures re-isolate |
| <a id="l-18"></a>L-18 | **Critical impact.** The dual mounts damaged NTFS on the lab production volumes (spot fix on D:, offline `chkdsk` on E:). [G-01](#g-01) is a data-loss risk, not a theoretical one |
| <a id="l-19"></a>L-19 | Rebooting inside the Automation kills the waiting trigger and DRS reports FAILED; the reboot moved into the trigger |
| <a id="l-20"></a>L-20 | A governance job stopped the untagged source overnight after a Terraform apply removed auto-added tags; DRS stalled. A stopped source looks like an outage, so replication alarms must page |
| <a id="l-21"></a>L-21 | DRS allows one recovery instance per source server: starting a recovery terminates a running drill (its clones are torn down by the EventBridge teardown) |
| <a id="l-22"></a>L-22 | ONTAP keeps a force-stopped host's sessions for over 10 min; sessions of a host EC2 reports stopped, terminated or missing are treated as stale and IQN rotation is the fence |
| <a id="l-23"></a>L-23 | **High.** Failback reverse replication replicates every disk including the iSCSI LUNs, and removing disks through the API is silently ignored. Reinstall the agent on the recovery instance boot-disk-only and verify before launching |
| <a id="l-24"></a>L-24 | DRS leaves resources outside Terraform (source server, replication and conversion SGs, recovery records, volumes and snapshots); the ONTAP consistency group can block FSx volume deletion. `lab-down` handles these |
| <a id="l-25"></a>L-25 | `/cluster/nodes` returns no records on FSxN; node names come from LIF home nodes |
| <a id="l-26"></a>L-26 | The initial sync is bound by the **source CPU** (agent compression), about 13 MB/s on a t3.large, not by the replication server. A smaller disk shortens it |
| <a id="l-27"></a>L-27 | The trigger was denied `ssm:StartAutomationExecution`: SSM checks the definition, the document and the execution ARN, and all three must be allowed. IAM took about 5 min to take effect although the simulator said allowed |
| <a id="l-28"></a>L-28 | DRS launched c5.xlarge, ignoring the source type; `configure-drs.sh` sets `InstanceType` |
| <a id="l-29"></a>L-29 | A drill takes about 28 min: DRS conversion ~15, boot ~5, trigger with reboot ~5, attach ~2.5. About 85 % is DRS and Windows boot |
| <a id="l-30"></a>L-30 | Every source reboot puts replication into `RESCAN` (~8 min for 35 GiB) and degrades RPO; schedule patch reboots outside drill windows |
| <a id="l-31"></a>L-31 | The status page lags a path failure by about a minute, like [L-22](#l-22) |
| <a id="l-32"></a>L-32 | Publishing the guest disk report inside attach added ~76 s; it is now a detached task |
| <a id="l-33"></a>L-33 | **High.** With AZ-A cut off the Lambda could not reach the ONTAP management endpoint, which lives in FSxN's active AZ. ONTAP GETs now wait up to 150 s; writes never retry. If FSxN has not failed over, re-run the post-launch action after it has |
| <a id="l-34"></a>L-34 | ONTAP keeps a partitioned but running host's sessions for ~12 min. Afterwards a recovery rotates the IQN without stopping it; stop the old source afterwards (the status page warns) |
| <a id="l-35"></a>L-35 | `terraform apply -target=<lambda>` also applied its dependency, the FSx file system, and reverted a manual throughput change. Make manual changes through variables |
| <a id="l-36"></a>L-36 | **High.** The agent's `--devices` is evaluated once, at install. With `autoReplicateNewDisks` on (the DRS default, also on the account template) the agent adopted 20 iSCSI LUNs that were mounted afterwards: 21 replicated disks, replication `STALLED`, a DRS staging volume per LUN. With it off for the source server, DRS did not adopt a newly mounted drive in 14 minutes; with it on, DRS adopted the 20 drives within about 7. Reinstalling the agent boot-disk-only restored a single disk ([L-23](#l-23)). The opposite control (turn it back on and watch the new drive get adopted) was not run on the same instance. `onboard.sh` and `install-drs-agent.sh` now run `update-replication-configuration --no-auto-replicate-new-disks`, the lab template sets `auto_replicate_new_disks = false`, and the readiness DRS agent check warns while it is on ([#131](https://github.com/varunrai/fsx-ontap-drs/issues/131)) |
| <a id="l-37"></a>L-37 | ONTAP listed the sessions of a stopped or terminated server for 12 to 13 minutes, so the old 240 s wait after a fencing stop always ran out (fence step 4 min 05 s). With no wait (2 s), the old server writing every 200 ms with write-through had no write land after the forced igroup removal, the same as with the wait. `vserver iscsi session shutdown` (private CLI passthrough, as `fsxadmin`) cleared a stopped server's sessions in about 2 s; a live initiator logged back in within about 1 s and, once removed from the igroup, saw no LUNs. So the removal is the fence and the shutdown is cleanup plus a liveness check ([#151](https://github.com/varunrai/fsx-ontap-drs/issues/151), [#152](https://github.com/varunrai/fsx-ontap-drs/issues/152)) |
| <a id="l-38"></a>L-38 | A source with no saved iSCSI logins (a SYSTEM startup task logs in without persistence only when the IMDS instance ID is the registered one) gave copies that needed no reboot while isolated: identity step 41 s and 43 s against 2 min 12 s and 2 min 10 s, server online to LUNs attached 1 min 18 s and 1 min 20 s against 2 min 49 s and 2 min 51 s. The source logged in 18.5 s after boot and had D: and E: online at 21 s. A recovered server whose task still named the old instance correctly declined to log in, so the attach must rewrite it ([#151](https://github.com/varunrai/fsx-ontap-drs/issues/151), [#153](https://github.com/varunrai/fsx-ontap-drs/issues/153)) |
| <a id="l-39"></a>L-39 | DRS sent the post-launch command 6 min 05 s and 6 min 21 s after LAUNCH_END, while the recovery instance's SSM agent was reachable about 23 s after it (CloudTrail, two FAST drills). The same drill with the trigger sent as soon as the SSM agent was online took 6 min 26 s and 6 min 31 s from job start to LUNs attached instead of 12 min 11 s and 12 min 33 s, with every safety step unchanged. The module now starts the trigger from an EC2 `running` event (`EarlyTrigger`) and keeps the DRS action as a fallback that only waits ([#150](https://github.com/varunrai/fsx-ontap-drs/issues/150)) |
| <a id="l-40"></a>L-40 | SSM reports an `aws:executeScript` step done only at fixed check points: a script of 1 s took 3.5 s, 2.5 to 11 s took 12.7 s, 12 to 38 s took 39.9 s, then every 27 s ([#162](https://github.com/varunrai/fsx-ontap-drs/issues/162)). A Prepare Lambda of about 14 s therefore took 40.0 s and each 7 s Lambda step 12.7 s (run 6). `aws:invokeLambdaFunction` took 14.1 s and 7.1 s for the same Lambdas, and a function error still fails the step, so the Lambda steps use it ([#163](https://github.com/varunrai/fsx-ontap-drs/issues/163)); it returns the response as one string, so an `Unpack` step (3.5 s) splits Prepare's. With a stub Lambda the Lambda steps went from 78.0 s to 40.4 s. A failed Lambda step now says only "Error type: Unhandled"; the error text is in the orchestrator's log |
| <a id="l-41"></a>L-41 | The trigger's `Import-Module AWSPowerShell` (443 SDK assemblies, a 73 MB format file) took 44 to 47 s on a warm t3.large and 125 to 130 s on copies launched from a fresh image; everything else in the trigger took about 1 s warm. Loading only `AWSSDK.Core` and `AWSSDK.SimpleSystemsManagement` from the module folder (with a resolver: the SSM SDK asks for System.Text.Json 6.0.0.11, the module ships 8.0.0.6) took 2.0 to 2.4 s warm and 17 to 18 s cold from trigger start to the Automation started, with no install. The branch's trigger on a cold copy: 12.0 s, against 35 s in run 6 ([#162](https://github.com/varunrai/fsx-ontap-drs/issues/162), [#163](https://github.com/varunrai/fsx-ontap-drs/issues/163)) |
| <a id="l-42"></a>L-42 | **High.** DRS's post-convert step (`AwsReplicationPostConvertService`, a delayed-start service) restarts every OPTIMAL launch a few minutes after boot: it installs the AWS PV drivers, restarts the instance (`SysWOW64\shutdown.exe`), installs EC2Launch v2 and logs "Post-convert complete" about 10 minutes after the first boot. FAST launches do not run it. With boot login a drill attached without persistence and its startup task declined (a copy), so the restart left the drill with no iSCSI sessions and no `D:` or `E:`. The attach now points the startup task at the drill instance too ([#166](https://github.com/varunrai/fsx-ontap-drs/issues/166)): in the next OPTIMAL drill the restart came at 07:10:14, the task logged in with the drill IQN at 07:10:54 and `D:` and `E:` were healthy. A restart in the middle of an attach failed the Automation (fails closed) until [#244](https://github.com/varunrai/fsx-ontap-drs/issues/244): the identity step now waits for post-convert to finish ([N-D1](#n-d1)) |

## 5. Post-refactor re-validation (2026-11)

Live runs of the refactored repository (module, `examples/lab`, `scripts/`), from a clean account state.

| Run | Covered | Result |
|-----|---------|--------|
| 1 | `lab-up`, `onboard`, drill, real recovery (first attempt failed closed as designed, passed after `allowFenceStop`), `lab-down` | Core path passed; found [F-1](#f-1) to [F-5](#f-5) |
| 2 | Same, on the final code after the fixes | All fixes confirmed live |
| 3 | Hosted status page on a lab | Pass: routes, redaction, structure, timing (cold 5-7 s, cached 0.04 s) |
| 4 | Which ONTAP roles work on FSx for ONTAP, plus the status Lambda with that user | Findings below |
| 5 | Scoped `ec2:CreateTags` ([#52a](https://github.com/varunrai/fsx-ontap-drs/issues/52)) on a live drill | Pass: both tags written, nothing denied. The recovery instance carries `AWSElasticDisasterRecoveryManaged`; its primary ENI carries no tags |
| 6 | Calls that must be refused ([#70](https://github.com/varunrai/fsx-ontap-drs/issues/70)) on a live drill | Partly covered, see [F-10](#f-10) |

| ID | Finding | Status |
|----|---------|--------|
| <a id="f-1"></a>F-1 | Preflight could not read LUN mappings or volume layout from real ONTAP; hermetic tests never exercised that path | Fixed ([#41](https://github.com/varunrai/fsx-ontap-drs/issues/41)), confirmed live in run 2 |
| <a id="f-2"></a>F-2 | `onboard` did not set the `drs-fsxn:host` tag the fencing stop needs | Fixed ([#41](https://github.com/varunrai/fsx-ontap-drs/issues/41), [#42](https://github.com/varunrai/fsx-ontap-drs/issues/42)); the set-when-missing branch is covered by hermetic tests only |
| <a id="f-3"></a>F-3 | `lab-down` did not remove DRS's default replication-server security group, so the VPC delete failed | Fixed ([#40](https://github.com/varunrai/fsx-ontap-drs/issues/40)), confirmed live |
| <a id="f-4"></a>F-4 | After a failed destroy the leftover listing was skipped for lack of a Region | Fixed ([#40](https://github.com/varunrai/fsx-ontap-drs/issues/40)), confirmed live |
| <a id="f-5"></a>F-5 | `lab-down` does not delete DRS snapshots by design | Fixed ([#40](https://github.com/varunrai/fsx-ontap-drs/issues/40)): exact snapshots deleted, `--purge-orphan-snapshots` for the rest |
| <a id="f-6"></a>F-6 | The status page had not been exercised against a live lab | Closed by run 3; failover, large clusters and other FSxN versions still untested |
| <a id="f-7"></a>F-7 | The drill QoS cap was not confirmed after the refactor | Covered in run 13 ([P-A1](#p-a1)) |
| <a id="f-8"></a>F-8 | A real recovery needs `allowFenceStop=true` beforehand | Documented ([#43](https://github.com/varunrai/fsx-ontap-drs/issues/43)), confirmed live |
| <a id="f-9"></a>F-9 | One DRS-tagged EBS volume stayed `available` after teardown | Not a defect: DRS removes it itself after a delay; `lab-down --purge-orphan-volumes` ([#51](https://github.com/varunrai/fsx-ontap-drs/issues/51)) deletes unattached ones under the snapshot-purge guard |
| <a id="f-10"></a>F-10 | The trigger guard, mode override and igroup checks passed on real runs, but no live test tried to make them refuse | Partly covered (run 6, [#70](https://github.com/varunrai/fsx-ontap-drs/issues/70)): `prepare` on a non-DRS instance (auto and both overrides), `open_network`/`verify_sessions` on a source, an invalid override and a contradicting override on a live drill were all refused (FailClosed) and changed nothing. The two igroup refusals (foreign initiator in a drill igroup; drill IQN in another igroup) were not run live: they need ONTAP write access, and the management endpoint is not reachable from the hosts. Unit-tested only until run 13, which ran both live ([P-A2](#p-a2)) |
| <a id="f-11"></a>F-11 | `ModifyNetworkInterfaceAttribute` unrestricted, `CreateTags` limited by key only, igroup rotation read-then-write | Mitigated ([#52](https://github.com/varunrai/fsx-ontap-drs/issues/52)): `CreateTags` is scoped to DRS-managed instances; the ENI carries no tags, so `ModifyNetworkInterfaceAttribute` cannot be tag-scoped; rotation re-checks before and after each add and rolls back on a concurrent writer. ONTAP REST has no atomic compare-and-set, so a very small window remains and the post-rotation check catches it |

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

## 6. Locked restore points and the AWS Backup copy (2026-12)

Lab runs 8 and 9 ([#188](https://github.com/varunrai/fsx-ontap-drs/issues/188)) for
[#180](https://github.com/varunrai/fsx-ontap-drs/issues/180): ap-southeast-1, FSx for ONTAP 9.19.1, one Windows host
with two LUNs. Run 9 used the one-volume layout ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)), the
ladder `5min:12:1` (a snapshot every 5 minutes, locked 1 hour), `lock_max_hours = 3`, and AWS Backup with a
deletable standard vault. Teardown was `lab-down.sh --wait-locks`.

| Test | Covered | Result |
|------|---------|--------|
| <a id="r-01"></a>R-01 | Onboarding with the ladder on one volume | Pass: policy attached, locking on, first locked snapshot taken |
| <a id="r-02"></a>R-02 | Retention floor (test 6), as the ONTAP admin over REST | Pass: deleting a locked snapshot (524481), an earlier expiry (6735178), locking off (524849) and deleting the volume (525058) were all refused. Shortening the policy's retention was accepted for future snapshots only ([R-F3](#r-f3)) |
| <a id="r-03"></a>R-03 | Drill from the newest locked snapshot and teardown (test 3) | Pass with two bugs, both fixed: [#200](https://github.com/varunrai/fsx-ontap-drs/issues/200) and [#201](https://github.com/varunrai/fsx-ontap-drs/issues/201) ([R-F1](#r-f1), [R-F2](#r-f2)). Teardown never touched the locked parent snapshot |
| <a id="r-04"></a>R-04 | Ransomware pattern (test 7): 36 GiB random write, then an in-place rewrite of the same 36 GiB | Pass: `ladder_check` measured 32 %/h (threshold 20), set the anomaly, froze the verified point (its lock extended) and published the alert |
| <a id="r-05"></a>R-05 | `matchDrsPit` drill under the anomaly (test 1c) | Pass: the drill cloned the newest locked snapshot from before the anomaly; its disk had no encrypted file while production did. Nothing after the anomaly was marked verified |
| <a id="r-06"></a>R-06 | Restore from the verified point (test 1) | Pass: `restore-lun.sh` kept an unlocked `pre_restore_*` snapshot and restored both LUNs in 3.9 s (script 47 s); the encrypted file was gone, disks healthy, four sessions; every locked snapshot unchanged. A first attempt was refused for a closing session of the host itself, which counts as foreign; it passed a minute later |
| <a id="r-07"></a>R-07 | Accidental delete (test 2) | Pass: a deleted file came back with a 3.0 s restore |
| <a id="r-08"></a>R-08 | Timing (test 8) | In-place restore: host stop to healthy disks 2 min 40 s to 5 min, the ONTAP restore 3 to 4 s; RPO is the ladder interval (5 min). AWS Backup: backup 9 min, restore 8 min 24 s. Drill attach 87 s |
| <a id="r-09"></a>R-09 | `clear_anomaly` | Pass: the anomaly moved to `anomalyHistory` with the reason |
| <a id="r-10"></a>R-10 | AWS Backup copy and `backup-restore-test.sh` | Pass (504 s for restore, LUN compare and scratch delete). A restored volume has locking off and only the unlocked backup snapshot: locks do not carry over, so the scratch volume deletes normally |
| <a id="r-11"></a>R-11 | Teardown with locked snapshots | Pass after one blocker: `lab-down.sh --wait-locks` waited for the last lock (the verified point, extended by the anomaly freeze, within the 3 h cap) and then found none running. The locks never blocked a delete: FSx deleted the lab volume, offline and with every lock expired, within seconds. `terraform destroy` first failed on two deleted clones still in the recovery queue ([R-F6](#r-f6)); after a purge through a temporary host, `lab-down` exited 0, Terraform state was empty and the Region held nothing from the lab |

| ID | Finding | Status |
|----|---------|--------|
| <a id="r-f1"></a>R-F1 | An account-wide `AWS-UpdateSSMAgent` State Manager association restarted the new instance's SSM agent 5 s after the trigger claimed the instance. That killed the trigger, and the once-marker it left made every later trigger wait, so the attach never started | Fixed ([#200](https://github.com/varunrai/fsx-ontap-drs/issues/200)): a marker whose owner is gone or hung is taken over, and the attach starts with an SSM idempotency token, so a takeover cannot start a second one. Windows harness and unit tests; live check in [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205) |
| <a id="r-f2"></a>R-F2 | A drill FlexClone inherits the parent's snapshot policy and locking. It took its own locked snapshot, and teardown could not delete it until that lock ran out. Turning locking off is refused while a lock runs and accepted afterwards; the clone then deleted | Fixed ([#201](https://github.com/varunrai/fsx-ontap-drs/issues/201)): policy `none` and locking off right after cloning; teardown retries the delete after the same steps and reports a clone it still cannot delete as held. Unit-tested; live check in [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205) |
| <a id="r-f3"></a>R-F3 | An admin can shorten the policy's retention for future snapshots without any alert; existing locks stay | Fixed ([#202](https://github.com/varunrai/fsx-ontap-drs/issues/202)): the hourly drift check alerts ([G-32](#g-32)); lab check in [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205) |
| <a id="r-f4"></a>R-F4 | Locked snapshots keep rewritten blocks for their whole retention: after the 36 GiB rewrite, snapshot space was 78 GB of a 150 GiB volume | Documented: [sizing note](../onboarding.md#ladder) |
| <a id="r-f5"></a>R-F5 | ONTAP refuses snapshot locking on a volume in a consistency group (918636, run 8) | By design: one volume per host for locks ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)); multi-volume hosts rely on the AWS Backup copy |
| <a id="r-f6"></a>R-F6 | After the last lock ran out, FSx refused to delete the lab volume because it "has one or more clones": a drill clone deleted by hand during the R-F2 check, without a recovery-queue purge, was still in the SVM recovery queue (12 h, [L-16](#l-16)). The orchestrator's teardown purges by drill tag; lab-down had no step that did, and once `terraform destroy` starts the Lambda is gone. The second queued clone was a probe clone made by hand. Both were purged from a temporary instance in the lab VPC (SSM endpoints, port forward to the management endpoint), and the destroy then passed | Fixed ([#210](https://github.com/varunrai/fsx-ontap-drs/issues/210)): `lab_cleanup` purges `drl_*` and `drsfsxn_rt_*` entries before destroy. Unit-tested; live check in [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205) |

Not covered (next lab run, [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)): the #200 and #201 fixes
live, the air-gapped vault copy, a recovery launch on the ladder, deleting a whole LUN and restoring it, and a
multi-volume host.

## 7. Several file systems and SVMs on one orchestrator (2026-12)

Lab run 10 ([#241](https://github.com/varunrai/fsx-ontap-drs/issues/241)) for the backend registry
([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125) phases 1-3), lab teardown with a running drill
([#145](https://github.com/varunrai/fsx-ontap-drs/issues/145)) and the open checks of section 6
([#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)). The run used ap-southeast-1, FSx for ONTAP 9.19.1 and one
orchestrator with three backends:
- `default`: SVM `svm_drs` on the primary file system, with APP01 (the ladder host, `5min:12:1`, `lock_max_hours = 1`) and APP02;
- `secondary`: SVM `svm_drs` on a second file system, with APP03;
- `test`: a second SVM, `svm_test`, on the primary file system, with APP05.

APP02 was also onboarded as a multi-volume host with a consistency group. Four
findings were fixed and deployed during the run; their tests are marked "after the fix". The lab was up 6 h 07 min.

| Test | Covered | Result |
|------|---------|--------|
| <a id="m-a1"></a>M-A1 | Registry parameter | Pass: `default`, `secondary` and `test`, each with its own prefix; `test` has the primary's file system and management IP with `svm_test` |
| <a id="m-a2"></a>M-A2 | Orchestrator secret policy | Pass: exactly the two admin secret ARNs, no wildcard |
| <a id="m-a3"></a>M-A3 | Shared resources | Pass: one Lambda, one set of SSM documents, one DiskReport association, one set of EventBridge rules |
| <a id="m-a4"></a>M-A4 | FSxN security groups | Pass: each file system's group has the drill iSCSI and Lambda management rules once; `test` adds none |
| <a id="m-a5"></a>M-A5 | Hosted status page with a read-only ONTAP user per file system (`fsxadmin-readonly`, cluster endpoint) | Pass: three file systems listed, each host keyed by backend (`default/APP01` ... `test/APP05`) on the right file system, no errors. The read-only user got HTTP 200 for reads and 403 for a write |
| <a id="m-a6"></a>M-A6 | Local status page from the lab Terraform | Pass: the same three backends; every `ontap_get` carried its backend name |
| <a id="m-b1"></a>M-B1 | `onboard.sh` without `--backend` | Pass: refused, naming the backends; nothing changed |
| <a id="m-b2"></a>M-B2 | `onboard.sh --fsx-id <secondary>` | Pass: `secondary` chosen; record under `/drs-fsxn-secondary/host/APP03` with `backend: secondary` |
| <a id="m-b3"></a>M-B3 | An unknown FSx id | Pass: refused with the names and their file systems |
| <a id="m-b4"></a>M-B4 | `drs-test.sh inspect` for the primary host, no `--backend` | Pass |
| <a id="m-b5"></a>M-B5 | `drs-test.sh settings` for APP03 | Pass: the record on `secondary` changed; nothing under the default prefix |
| <a id="m-b6"></a>M-B6 | `inspect <APP02 drill>` with a stale `DRS_FSXN_BACKEND=secondary` | Pass: APP02's drill from `default` (routing by instance) |
| <a id="m-b7"></a>M-B7 | `preflight.sh --backend secondary` for APP03 | Pass: its two LUNs and the secondary SVM's LIFs |
| <a id="m-b8"></a>M-B8 | APP05 with only the shared FSx id, then `--backend test` | Pass after [M-F1](#m-f1): refused ("serves several entries"), then onboarded under `/drs-fsxn-test` with only `svm_test` volumes tagged |
| <a id="m-b9"></a>M-B9 | `preflight_facts` with another backend's SVM | Pass (after [M-F1](#m-f1)): refused with a clear message; without an SVM the backend's own facts |
| <a id="m-c1"></a>M-C1 | Drill clone of the ladder host ([#201](https://github.com/varunrai/fsx-ontap-drs/issues/201)) | Pass: the clone of the newest locked snapshot had policy `none` and locking off; terminating the drill removed clone and igroup unaided (1 min 35 s) |
| <a id="m-c2"></a>M-C2 | Trigger claim ([#200](https://github.com/varunrai/fsx-ontap-drs/issues/200)) | Pass: one attach Automation; the second early trigger and DRS's own post-launch trigger waited for it. The agent-update association ran but the agent was current, so no restart and no takeover happened: the takeover path stays unit-tested only |
| <a id="m-c3"></a>M-C3 | Ladder drift ([#202](https://github.com/varunrai/fsx-ontap-drs/issues/202)) | Pass: retention `PT1H` shortened to `PT30M` on ONTAP; `ladder_check` reported drift for APP01 on `default` only, the SNS alert arrived and the status page check went critical. `onboard.sh --backend default --ladder 5min:12:1` put `PT1H` back and the next check sent "ladder restored". The status page's fix command lacks `--backend` ([M-F4](#m-f4)) |
| <a id="m-c4"></a>M-C4 | `restore-lun.sh` from a ladder snapshot | Pass after [M-F3](#m-f3): two LUNs in 3.9 s (46 s end to end); `pre_restore_*` is unlocked |
| <a id="m-c5"></a>M-C5 | Delete a whole LUN, restore it by hand (lab guide) | Pass: `restore-file` and `lun mapping create` with the old LUN id took 2 s; the drive came back with its data, after bringing the disk online in Windows ([M-F6](#m-f6)) |
| <a id="m-c6"></a>M-C6 | Real recovery of the ladder host (`allowFenceStop`) | Pass: source stopped, only `ig_app01` rotated, both drives healthy with the newest production write; the ladder kept taking locked snapshots |
| <a id="m-c7"></a>M-C7 | `lab_release_ladder` and the ladder-check rule off | Pass: no snapshot after the release; the last lock ended within 1 h |
| <a id="m-d1"></a>M-D1 | Drill of APP03 (`secondary`) | Pass: clone and snapshot only on the secondary SVM; sessions to its LIFs only |
| <a id="m-d2"></a>M-D2 | Drill of APP02 (`default`) at the same time | Pass: each guest logged in to its own SVM's LIFs |
| <a id="m-d3"></a>M-D3 | Three drill instances terminated at once | Pass: one teardown per instance, each removed only its own objects (APP02: both consistency-group clones and the group snapshot); volume lists before and after equal on both file systems |
| <a id="m-d4"></a>M-D4 | Real recovery of APP03 | Pass: refused first while the source was running with sessions and `allowFenceStop` was off (fails closed, nothing changed); with it on, only `ig_app03` on the secondary file system was rotated |
| <a id="m-d5"></a>M-D5 | Lambda management access to `secondary` revoked | Pass: a drill of APP03 failed closed (isolated, nothing cloned), a drill of APP02 worked at the same time, and `sweep` reported `secondary` failed (SNS) with `default` and `test` normal |
| <a id="m-d6"></a>M-D6 | A record naming an unknown backend | Pass: `sweep` listed it as unowned; a drill failed closed and was isolated |
| <a id="m-d8"></a>M-D8 | Drill of APP05 (`svm_test`) beside a drill of APP02 (`svm_drs`, same file system); multi-volume drill ([#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)) | Pass after [M-F5](#m-f5): each clone in its own SVM, APP05's guest only on `svm_test` LIFs. APP02's consistency-group drill attached all three disks with their data; terminating both removed each SVM's clones and nothing else |
| <a id="m-d9"></a>M-D9 | Real recovery of APP05 | Pass: only `ig_app05` in `svm_test` rotated; `ig_app01` and `ig_app02` in `svm_drs` on the same file system unchanged |
| <a id="m-d10"></a>M-D10 | A record under another backend's prefix | Pass: the drill failed closed ("whose records live under /drs-fsxn-test") |
| <a id="m-d11"></a>M-D11 | Status page after D1-D10, and with `secondary` unreachable | Pass: each host on its own file system with its state; during the outage only the secondary file system showed `unknown`. Automation reads were throttled ([M-F7](#m-f7)) |
| <a id="m-f-1"></a>M-F-1 | `backup-restore-test.sh` on APP03 | Pass: backup 8 min, restore, LUN compare and scratch delete 503 s; the backend came from the volume's file system |
| <a id="m-f-2"></a>M-F-2 | Restore metadata | A flat object of strings with PascalCase keys (`FileSystemId`, `Lifecycle`, `Name`, `OntapConfiguration` as a JSON string, `VolumeId`, `VolumeType`) and `aws:backup:request-id` |
| <a id="m-f-3"></a>M-F-3 | `start-restore-job` metadata `Name` | Honoured: the scratch volume had the requested name |
| <a id="m-f-4"></a>M-F-4 | `aws:backup:request-id` | Differs on every `get-recovery-point-restore-metadata` call |
| <a id="m-g"></a>M-G | `lab-down.sh --yes --wait-locks --purge-orphan-snapshots --purge-orphan-volumes` with a drill running | Pass on the second run. The first waited for the last lock, then stopped before `terraform destroy`: FSx still listed the drill clone the orchestrator had deleted ([M-F8](#m-f8)). After that record was removed, the rerun destroyed everything (the first destroy hit the backup vault while its recovery points were being deleted; the built-in retry passed). Terraform state empty; nothing from the lab left in the Region |

| ID | Finding | Status |
|----|---------|--------|
| <a id="m-f1"></a>M-F1 | With several backends, `preflight.sh` sent the Terraform `svm_name` as an SVM override, so APP05 on `svm_test` failed with no LUNs mapped | Fixed ([#242](https://github.com/varunrai/fsx-ontap-drs/issues/242)): no override when a backend is named; the Lambda refuses another backend's SVM |
| <a id="m-f2"></a>M-F2 | **High.** Every OPTIMAL drill failed closed (4 of 4): DRS's post-convert step resets the network adapter about 2 min after boot, inside the attach ([L-42](#l-42)) | Fixed ([#244](https://github.com/varunrai/fsx-ontap-drs/issues/244)): the identity step waits until post-convert has finished (bounded, fails closed); OPTIMAL drills and a recovery passed in run 11 ([N-D1](#n-d1) to [N-D4](#n-d4)) |
| <a id="m-f3"></a>M-F3 | `restore-lun.sh` refused a stopped host: ONTAP kept its sessions for over 12 min with no connections, and those counted as another machine | Fixed ([#246](https://github.com/varunrai/fsx-ontap-drs/issues/246)) |
| <a id="m-f4"></a>M-F4 | The status page's ladder fix command has no `--backend`, so it fails with several backends | Fixed ([#245](https://github.com/varunrai/fsx-ontap-drs/issues/245)): the readiness fixes add `--backend <registry name>`; lab-verified in run 11 ([N-F1](#n-f1)) |
| <a id="m-f5"></a>M-F5 | A drill on a second SVM of a file system failed closed: QoS policy names are unique across the cluster | Fixed ([#248](https://github.com/varunrai/fsx-ontap-drs/issues/248)): a second SVM gets `drs_drill_qos_<svm>` |
| <a id="m-f6"></a>M-F6 | A LUN restored after a delete has a new serial; Windows keeps the disk offline (policy) and read-only until `Set-Disk` | Documented in the lab guide's deleted-LUN steps ([#250](https://github.com/varunrai/fsx-ontap-drs/issues/250)) |
| <a id="m-f7"></a>M-F7 | Status page: backends sharing one automation document each read its executions, and SSM throttles | Fixed ([#251](https://github.com/varunrai/fsx-ontap-drs/issues/251)): each document is read once per refresh; an unread execution no longer hides the others; lab-verified in run 11 ([N-F2](#n-f2)) |
| <a id="m-f8"></a>M-F8 | `lab-down` step a2 waits on the FSx listing, which kept an ONTAP-deleted clone for over 20 min. A scheduled AWS Backup job on a lab volume also had to finish first (FSx backup jobs cannot be stopped) | Fixed ([#253](https://github.com/varunrai/fsx-ontap-drs/issues/253)): a2 deletes through FSx a torn-down clone ONTAP no longer has; f waits (bounded) for running backup jobs; the stale-clone delete lab-verified in run 11 ([N-G](#n-g)), the backup-job wait not (no job ran) |
| <a id="m-f9"></a>M-F9 | Re-onboarding a host that dropped a volume and its consistency group kept both in the record | Fixed ([#252](https://github.com/varunrai/fsx-ontap-drs/issues/252)): a rerun drops a `consistencyGroup` ONTAP no longer has the volumes in; the volume labels are an operator setting (`volumes` in `--settings`), replaced only when given; lab-verified in run 11 ([N-E](#n-e)) |

From the section 6 list, this run covered:
- #201 live;
- the drift check;
- a recovery launch on the ladder host;
- a whole-LUN delete and restore;
- a multi-volume host.

Not covered: the #200 takeover live (no agent restart happened), the air-gapped vault copy, and OPTIMAL drills (blocked by [#244](https://github.com/varunrai/fsx-ontap-drs/issues/244); covered in [section 8](#n-d1)).

## 8. OPTIMAL launches and the run 10 follow-ups (2026-12)

Lab run 11 ([#264](https://github.com/varunrai/fsx-ontap-drs/issues/264)) settled how DRS's post-convert step ends
([#244](https://github.com/varunrai/fsx-ontap-drs/issues/244)) and checked the run 10 fixes in the lab. The run used
ap-southeast-1, FSx for ONTAP 9.19.1 and one 128 MBps file system with two SVMs on one orchestrator:
- `default` (`svm_drs`): APP01, the ladder host (`5min:12:1`, `lock_max_hours = 1`), OPTIMAL;
- `test` (`svm_test`): APP05, no ladder, `snapshotSelection: latest`, FAST and then OPTIMAL.

Two findings were fixed and deployed during the run. The lab was up 5 h 44 min (22:54Z to 04:38Z).

| Test | Covered | Result |
|------|---------|--------|
| <a id="n-a1"></a>N-A1 | Post-convert on a FAST launch | `AwsReplicationPostConvertService` ran at boot and finished in about 40 s ("No conversion done"). It wrote `post_launch_scripts_ran` in the replication agent folder, containing the launched instance's ID. The service is installed on the sources too (Stopped, Auto), but they have no such file |
| <a id="n-a2"></a>N-A2 | Post-convert on an OPTIMAL launch, before the fix | The service is delayed-start: Stopped for about 2 min after the second boot, then running. It restarted Windows (`SysWOW64\shutdown.exe`) and ran again after that boot. `post_launch_scripts_ran` appeared only at the end, about 10.5 min after the first boot. The attach passed only because it ended 10 s before post-convert started ([M-F2](#m-f2)) |
| <a id="n-d1"></a>N-D1 | OPTIMAL drill of APP01 with the fix, twice | Pass both times. The identity step waited (250 s in the first) through post-convert's restart; after the reboot the SSM agent ran the same command again (one step execution). `D:` and `E:` were healthy. Launch to attach took about 11 min |
| <a id="n-d2"></a>N-D2 | FAST drill of APP05 with the fix | Pass: "waited 0 s"; Automation 89 s (76 s before the fix) |
| <a id="n-d3"></a>N-D3 | OPTIMAL drill of APP05 (`test`) | Pass: the same wait on the second backend; `D:` and `E:` healthy |
| <a id="n-d4"></a>N-D4 | Real OPTIMAL recovery of APP05 (`allowFenceStop`) | Pass: the source was stopped. The guest waited 120 s, was restarted by post-convert, and then waited 260 s. Only then did it rotate the IQN. 4 sessions from the new IQN; `D:` and `E:` healthy with the production markers; teardown after terminate |
| <a id="n-e"></a>N-E | Re-onboarding drops a stale consistency group ([#252](https://github.com/varunrai/fsx-ontap-drs/issues/252)) | Pass: after `drs-test.sh --backend test settings '{"consistencyGroup":"cg_gone"}'`, `onboard.sh` (same options) logged "dropping consistencyGroup cg_gone". The record equalled the one before, key for key; a rerun left it unchanged |
| <a id="n-f1"></a>N-F1 | Hosted readiness fix names `--backend` ([#245](https://github.com/varunrai/fsx-ontap-drs/issues/245)) | Pass: with the ladder retention shortened to `PT30M`, the `ladder` check went crit with `scripts/onboard.sh --backend default ... --ladder 5min:12:1`. Run as printed it put `PT1H` back, and the next `ladder_check` cleared the drift |
| <a id="n-f2"></a>N-F2 | Shared automation reads ([#251](https://github.com/varunrai/fsx-ontap-drs/issues/251)) | Pass: 10 refreshes in 5 min, each HTTP 200 in 2.4 to 4.1 s with no errors. No throttling in the status Lambda's log. Each of the run's 6 attach Automations appeared once in the feed |
| <a id="n-g"></a>N-G | `lab-down.sh --yes --wait-locks --purge-orphan-snapshots --purge-orphan-volumes` with a drill running ([#253](https://github.com/varunrai/fsx-ontap-drs/issues/253)) | Pass on the second run. The first stopped with nothing changed: the drill passed during the wait and extended a lock past lab-down's start-time deadline ([N-F4](#n-f4)). The rerun waited out that lock. a2 found the clone gone from ONTAP but listed by FSx and deleted it through FSx. No backup job was running. `terraform destroy` passed on its first try (98 resources); region clean |

| ID | Finding | Status |
|----|---------|--------|
| <a id="n-f3"></a>N-F3 | The identity step piped the post-convert wait into `Out-Null`, so its log lines reached only the guest's file log, not the step output | Fixed during the run ([#266](https://github.com/varunrai/fsx-ontap-drs/issues/266)); the later drills logged the wait in the step output |
| <a id="n-f4"></a>N-F4 | `lab-down` measured `lock_max_hours` from its own start. A drill that passed during the wait extended its restore point's lock to that moment + `lock_max_hours`, past that deadline, and lab-down stopped (exit 3, nothing changed) | Fixed after the run ([#268](https://github.com/varunrai/fsx-ontap-drs/issues/268)): the cap is measured from each check; hermetic tests |
| <a id="n-f5"></a>N-F5 | Enabling the hosted page with a second SVM needs an `additional_status_ontap` entry for it; one cluster-scoped read-only user serves both | As designed (validation message names it) |

Not covered: the air-gapped vault copy and the #200 takeover live.

## 9. The 2026-12 review fixes live, and the fixes they led to (2026-12)

Lab run 12 checked the fixes of the 2026-12 code review (PRs #293 to #345, issues #274 to #327) on a live lab, and
the open items of [#205](https://github.com/varunrai/fsx-ontap-drs/issues/205). The run used ap-southeast-1, FSx for
ONTAP 9.19.1P4D3 and two 128 MBps file systems on one orchestrator:
- `default` (`svm_drs` on the first file system): APP01, the ladder host (`5min:12:1`, `lock_max_hours = 1`), OPTIMAL;
- `secondary` (`svm_drs` on a second file system): APP03, the ladder, OPTIMAL.

`enable_backup` and the hosted status page were on (a read-only `fsxadmin-readonly` user per file system). Five
findings were fixed, merged and deployed into the running lab, and the tests were run again (O-G). The lab was
deployed at 01:51Z; this section covers it until 12:02Z.

| Test | Covered | Result |
|------|---------|--------|
| <a id="o-a1"></a>O-A1 | Fresh deploy with `lab-up.sh --yes --onboard-all` | Pass: 101 resources, the file systems in 14 and 15 min, both hosts onboarded 37 min after the start. The second file system's resources are named `drs-fsxn-secondary*` ([#313](https://github.com/varunrai/fsx-ontap-drs/issues/313)); preflight read the IQN from the host ([#279](https://github.com/varunrai/fsx-ontap-drs/issues/279)) |
| <a id="o-a2"></a>O-A2 | Terraform and IAM after the deploy | Pass: a second plan had no changes ([#314](https://github.com/varunrai/fsx-ontap-drs/issues/314)). The DiskReport association targets `tag:drs-fsxn:deployment`, and the disk reports reached the status page ([#317](https://github.com/varunrai/fsx-ontap-drs/issues/317)). The recovery role is denied every backend's host records, and the Lambda has `RECOVERY_ROLE_NAME` and `ssm:GetAutomationExecution` ([#316](https://github.com/varunrai/fsx-ontap-drs/issues/316)) |
| <a id="o-b1"></a>O-B1 | ONTAP paging ([#280](https://github.com/varunrai/fsx-ontap-drs/issues/280)) | Pass: `ontap_get` on the iSCSI sessions with `max_records: 1` returned all 4 on each file system |
| <a id="o-b2"></a>O-B2 | Lambda errors in the scripts ([#281](https://github.com/varunrai/fsx-ontap-drs/issues/281)) | Pass: an unknown action makes `invoke_lambda` exit 1 with the Lambda's message |
| <a id="o-b3"></a>O-B3 | Setting types ([#327](https://github.com/varunrai/fsx-ontap-drs/issues/327)) | Pass: `sessionsPerTarget` 9, `"2"` and `true`, `bootLogin: "true"` and `allowFenceStop: 1` were refused; the host record was unchanged, byte for byte |
| <a id="o-b4"></a>O-B4 | Preflight with another host's IQN ([#279](https://github.com/varunrai/fsx-ontap-drs/issues/279)) | Pass: `host_iqn` FAIL, naming the IQN the host reports |
| <a id="o-b5"></a>O-B5 | One unreachable file system ([#290](https://github.com/varunrai/fsx-ontap-drs/issues/290), [#286](https://github.com/varunrai/fsx-ontap-drs/issues/286), [#325](https://github.com/varunrai/fsx-ontap-drs/issues/325)) | Pass: with the Lambda's 443 rule on `secondary` removed, `ladder_check` took 172 s (one 150 s wait, then "not retried yet") and checked `default`. The status page showed APP03 as `warn` ("could not read ONTAP"), not healthy, and cleared 23 s after the rule was back |
| <a id="o-b6"></a>O-B6 | A second igroup mapping a host LUN ([#278](https://github.com/varunrai/fsx-ontap-drs/issues/278)) | Pass: with `ig_foreign_lab` mapping APP03's `lun0`, the restore was refused, naming the foreign initiator; without it, the dry run gave a plan |
| <a id="o-b7"></a>O-B7 | Restore under an anomaly ([#274](https://github.com/varunrai/fsx-ontap-drs/issues/274)) | Pass, five cases: the default refused when no verified point is older than `since`; a newer named snapshot refused; an older one planned; `--allow-after-anomaly` planned; with `since` moved later, the default took `lastVerifiedGood`. `clear_anomaly` kept the reason in `anomalyHistory` |
| <a id="o-b8"></a>O-B8 | `lastVerifiedGood` drill after an anomaly ([#275](https://github.com/varunrai/fsx-ontap-drs/issues/275)) | Pass: prepare failed closed before cloning ("was not taken before the anomaly"); the drill was contained (no sessions) and no clone was made |
| <a id="o-c1"></a>O-C1 | OPTIMAL drill of APP01 | The attach passed: post-convert waited 280 s across its restart, the drill IQN had 4 sessions, D: and E: were healthy, and `lastVerifiedGood` was recorded. DRS reported its post-launch action FAILED ([O-F2](#o-f2)) |
| <a id="o-c2"></a>O-C2 | Who may start the attach ([#316](https://github.com/varunrai/fsx-ontap-drs/issues/316)) | Pass: `ExecutedBy` for an instance-profile session is `arn:aws:sts::<account>:assumed-role/<prefix>-recovery/<instance-id>`, and every launch logged "started by the instance itself". From the drill instance, the host records of both backends were denied. AttachLuns for the production instance was refused ("may attach only itself"), and AttachLuns for itself with `AllowFenceStop=true` was refused ("break-glass parameter"); nothing was changed |
| <a id="o-c3"></a>O-C3 | Containment of a logged-in drill ([#276](https://github.com/varunrai/fsx-ontap-drs/issues/276)) | Pass: the refused run's failure path ran `finalize` (`Failed`): "4 iSCSI session(s) shut down"; ONTAP showed only the production IQN, and the guest had 0 connections and could not reach 3260 |
| <a id="o-c4"></a>O-C4 | The #276 premise and the stop permission | Settled. After the drill's interface was moved into the isolated group by hand, 150 write-through writes to D: over 150 s all succeeded (6 to 8 ms), ONTAP kept the drill IQN's 4 sessions, and only new connections to 3260 failed. `finalize` then shut the sessions down, and the next write failed ("The device is not connected"). The IAM simulator allows `ec2:StopInstances` on the drill (tagged `drs-fsxn:host`) through `Ec2FenceStop`, and denies it without the tag |
| <a id="o-c5"></a>O-C5 | Real OPTIMAL recovery of APP03 (`allowFenceStop`) | Pass: the source was stopped and its 4 sessions shut down, and the IQN was rotated. 4 sessions from the new IQN; D: and E: had the production markers written just before. `drs-test.sh terminate` of the recovery instance without `CONFIRM=yes` was refused ([#321](https://github.com/varunrai/fsx-ontap-drs/issues/321)) |
| <a id="o-c6"></a>O-C6 | A drill of APP03 after its recovery ([#318](https://github.com/varunrai/fsx-ontap-drs/issues/318)) | The drill was accepted through the record's `previousInstanceId` and attached, but DRS terminated the recovered server when it launched the drill ([O-F4](#o-f4)) |
| <a id="o-d1"></a>O-D1 | Status page | Pass: the hosted JSON had no instance, file system, `svm-`, `fsvol-`, `snap-`, `eni-`, `vpc-` or `ami-` ID, account number, ARN, IQN or real IP address ([#324](https://github.com/varunrai/fsx-ontap-drs/issues/324)). The local server returned 403 for a foreign, missing or wrong-port `Host` ([#323](https://github.com/varunrai/fsx-ontap-drs/issues/323)). A malformed disk report dropped only that host's drives ([#287](https://github.com/varunrai/fsx-ontap-drs/issues/287)) |
| <a id="o-e1"></a>O-E1 | AWS Backup restore (#205, from #222) | Pass: `backup-restore-test.sh` restored APP01's newest recovery point to the exact scratch name asked for, compared the LUNs and deleted it (501 s). The restore metadata is an object whose `OntapConfiguration` is a JSON string; `aws:backup:request-id` differs on every call |
| <a id="o-e2"></a>O-E2 | Failed backup job alert ([#360](https://github.com/varunrai/fsx-ontap-drs/pull/360)) | Pass: a backup job started with a role that denies `fsx:CreateBackup` ended FAILED; the rule matched it once, invoked SNS once with no failed invocation, and the alert topic published 1 message |
| <a id="o-g"></a>O-G | The tests again, after the fixes were deployed | Pass. The hosted page rebuilt in one apply ([O-F1](#o-f1)). Each launch got one EarlyTrigger although EC2 still sent `running` twice ([O-F3](#o-f3)). Drills recorded `lastDrill`, and APP01's last-drill check went from crit to pass ([O-F2](#o-f2)). `drs-test.sh` refused a drill and an unconfirmed second recovery of the recovered host ([O-F4](#o-f4)). A third recovery of APP03 passed every step ([O-F5](#o-f5)). The quick checks (O-B1 to O-B4, O-D1) passed again. Later, with [#354](https://github.com/varunrai/fsx-ontap-drs/pull/354) to [#356](https://github.com/varunrai/fsx-ontap-drs/pull/356) and [#361](https://github.com/varunrai/fsx-ontap-drs/pull/361) deployed: paging, batched reads and `ladder_check` over the kept-alive connection; preflight in 52 s instead of about 100 s; the split modules and `diagram.js` served |

| ID | Finding | Status |
|----|---------|--------|
| <a id="o-f1"></a>O-F1 | The first apply with the hosted page failed with Lambda 409 "concurrent update". AWS provider 6.75 adds the two Function URL permissions itself when it creates the URL, at the same time as the module's own two | Fixed ([#346](https://github.com/varunrai/fsx-ontap-drs/pull/346)): the permissions wait for the URL |
| <a id="o-f2"></a>O-F2 | On all four OPTIMAL launches DRS's "FSxN attach LUNs" action ended FAILED although the attach passed. DRS's run of the trigger only waits for the attach, and post-convert's restart ended that wait. `drs-test.sh` exited 1 and the status page showed the last drill as crit. Visible since #282 made the script check the action | Fixed ([#348](https://github.com/varunrai/fsx-ontap-drs/pull/348)): `finalize` records `lastDrill`; the status page and `drs-test.sh` judge by the attach. The DRS console can still show the action as failed |
| <a id="o-f3"></a>O-F3 | EC2 sent `running` twice for each launch, 1 to 2 min apart, and `early_trigger` started two EarlyTrigger Automations. The second failed writing the guest library the first had open | Fixed ([#347](https://github.com/varunrai/fsx-ontap-drs/pull/347)): a client token per instance; SSM returns the first run |
| <a id="o-f4"></a>O-F4 | DRS keeps one launched instance per source server: a drill started after a real recovery made DRS terminate the recovered server (`TerminateInstances` by `drs.amazonaws.com` 2 s after `start-recovery`), before any orchestrator step | Fixed ([#349](https://github.com/varunrai/fsx-ontap-drs/pull/349)): `drs-test.sh drill` refuses while a recovery instance is live, and `recovery` needs `CONFIRM_REPLACE=yes`. The DRS console has no such check; docs say to fail back first |
| <a id="o-f5"></a>O-F5 | A second recovery of APP03 failed closed in `open_network` after the fence: its rotation moved the replicated source out of `instanceId` and `previousInstanceId`, and the #318 check ([#332](https://github.com/varunrai/fsx-ontap-drs/pull/332)) then refused it and contained the new server | Fixed ([#350](https://github.com/varunrai/fsx-ontap-drs/pull/350)): a recovery records `sourceInstanceId`. A record already damaged this way needs it set once by hand (done in the lab) |

Not covered: #290 step 2 (a drill during a Multi-AZ failover), the #200 takeover live, the air-gapped vault copy (a
vault was created and deleted while still empty: AWS's minimum retention is 7 days) and keyboard handling on the
status page's host cards. The lab was not torn down in this run, so `lab-down.sh` (#319, #285) is still to be run.

## 10. Lab run 13: the tests that were never run, and the open lab checks (2026-12)

2026-12-15, ap-southeast-1, one Multi-AZ file system with two SVMs: APP01 in `svm_drs`, APP05 in `svm_test`.

| ID | Test | Result |
|----|------|--------|
| <a id="p-a1"></a>P-A1 | The drill QoS cap ([F-7](#f-7), [#80](https://github.com/varunrai/fsx-ontap-drs/issues/80)) | Pass: the clone had `drs_drill_qos` (5000 IOPS, 50 MB/s). A 1500 MiB write-through write from the drill instance ran at 53 MB/s; with the policy taken off the clone, 150 MB/s; with it back, 53 MB/s |
| <a id="p-a2"></a>P-A2 | The two igroup refusals ([F-10](#f-10)) | Pass: `prepare` on a live drill failed closed with the drill IQN in a second igroup, and with a foreign initiator in the drill igroup, naming each |
| <a id="p-a3"></a>P-A3 | An operator without `ssm:SendCommand` ([T-17](#t-17) c) | DRS's post-launch command was refused (`AccessDenied` in CloudTrail) and the job showed no post-launch status at all. The early trigger ([#150](https://github.com/varunrai/fsx-ontap-drs/issues/150)) attached anyway, so the drill's disks came up |
| <a id="p-a4"></a>P-A4 | The same operator, set up as the docs said | **Fail**: with the DRS console policy and `drs-operator`, the launch failed at `RunInstances`: not authorized for `iam:PassRole` on the recovery role. With that permission added it launched. Fixed in [#371](https://github.com/varunrai/fsx-ontap-drs/pull/371) |
| <a id="p-b1"></a>P-B1 | A multi-volume drill with a LUN outside the consistency group ([#148](https://github.com/varunrai/fsx-ontap-drs/issues/148)) | Pass: the attach failed closed naming the volume, with no snapshot or clone made. The group held a scratch volume and the message named `app05_data`: ONTAP refuses a group for a volume with snapshot locking ([R-F5](#r-f5)) |
| <a id="p-b2"></a>P-B2 | The air-gapped vault copy ([#205](https://github.com/varunrai/fsx-ontap-drs/issues/205)) | The copy of a recovery point from a file system on the AWS managed key failed: "it is not Customer KMS key Encrypted". The failed job raised the backup alert |
| <a id="p-c1"></a>P-C1 | Status page alerts on live data ([#144](https://github.com/varunrai/fsx-ontap-drs/issues/144)) | Pass for MPIO degraded on a drill, replication lag over 300 s, a drill clone past its TTL, a failed post-launch and one grouped row for two hosts: level, text, time and deep link, and the cleared list. The page's own code ran on the live payloads in a simulated browser, so scrolling and highlighting were not seen. Fenced alert: see P-C2; the checks that need a person: see P-C3 |
| <a id="p-c2"></a>P-C2 | The fenced-server alert and the "failed over" pill ([#144](https://github.com/varunrai/fsx-ontap-drs/issues/144), [#364](https://github.com/varunrai/fsx-ontap-drs/issues/364)) | Pass: after the source logged out of iSCSI, a real recovery of APP01 raised "old source still running, fenced by IQN rotation (no LUNs) - stop it", and its deep link highlighted only that instance. The "failed over" pill appeared once. Drive letters showed on the page about a minute after the attach, because the guest disk report lags. Again run in a simulated browser |
| <a id="p-c3"></a>P-C3 | The hosted page and the bell ([#144](https://github.com/varunrai/fsx-ontap-drs/issues/144)) | Pass: the Function URL answered 200, identifiers were aliased, and the bell worked. Not covered: screen reader, keyboard, reduced motion, phone width and blocked localStorage, which need a person |
| <a id="p-d1"></a>P-D1 | LUN restore (`restore-lun.sh`, APP05) | Pass: the dry run was refused while the host ran. After a "GOOD" marker, a ladder snapshot, a "DAMAGED" overwrite and a stop, the dry run planned both LUNs and `--yes` restored them in 3.4 s, keeping an unlocked `pre_restore` copy. The marker read "GOOD" after the start, both disks were healthy and 4 sessions were up |
| <a id="p-d2"></a>P-D2 | Failback of APP01 | Pass. A marker written on D: in the DR zone survived. Reverse replication copied all 3 disks (as documented, L-23); `install-drs-agent.sh` on the recovery instance left one. It reached `FAILBACK_READY_FOR_LAUNCH` in about 15 min. With `LAUNCH_SUBNET_ID` set, the new instance came up in the production subnet and security group, the IQN rotated, the igroup held only the new IQN, and the marker and 4 sessions were present. DRS showed the attach action FAILED while the attach Automation succeeded ([#348](https://github.com/varunrai/fsx-ontap-drs/issues/348)). The old DR instance was left stopped. **Two gaps**: `drs-test.sh recovery` refused without `CONFIRM_REPLACE=yes` (the guide now says so, [#374](https://github.com/varunrai/fsx-ontap-drs/pull/374)); and `lab-down.sh` could not find the server, because DRS lists it under the new instance (fixed in [#373](https://github.com/varunrai/fsx-ontap-drs/pull/373)) |
| <a id="p-d3"></a>P-D3 | Staging-area tags ([#112](https://github.com/varunrai/fsx-ontap-drs/issues/112)) | Pass: DRS copied the tag onto the replication-server volume 30 s after the change, and onto new snapshots of the tagged source. `ensure_replication_settings` added the deployment tag next to an existing tag, and a second run changed nothing. Fixed in [#373](https://github.com/varunrai/fsx-ontap-drs/pull/373) |
| <a id="p-e1"></a>P-E1 | TLS verification of the ONTAP management endpoint ([#24](https://github.com/varunrai/fsx-ontap-drs/issues/24)) | Parked, with a finding: the file system endpoint presents a certificate from "FSx CA for ONTAP-1" with the DNS name as its SAN. The handshake passes by DNS name against AWS's published CA bundle, and fails by IP or with the system CAs only. The SVM endpoint is self-signed |
| <a id="p-e2"></a>P-E2 | Teardown with a drill still launching ([#126](https://github.com/varunrai/fsx-ontap-drs/issues/126)) and the log groups ([#366](https://github.com/varunrai/fsx-ontap-drs/issues/366)) | Pass for both. The drill's server and the failed-back APP01 server were found and removed with no manual step; the orchestrator and status log groups stayed deleted after the destroy. Teardown needed three runs: two failed because the SSO token expired during the 90-minute lock wait (not a script fault). **Gap**: the failback-launched instance and its data volume were not terminated, so the subnet and security group could not be deleted until they were removed by hand |

Not covered: the checks on the hosted page that need a person (P-C3), and the cleanup of the failback-launched instance and its volume (P-E2).
