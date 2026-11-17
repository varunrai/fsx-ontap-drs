# Architecture, code review and lab findings

> Paths and commands in this log are as they were during validation (before the repository refactor): `lambda/`, `terraform/`, `guest/` and `ssm/` are now `src/orchestrator/`, `examples/lab/` and `modules/orchestrator/`, `src/guest/` and `modules/orchestrator/ssm/`. IDs are lab-internal references; see [README](./README.md).

Senior AWS architect / developer review (2026-11-14) followed by lab runs in two accounts (2026-11-14/15).
§1–2: design review and code bugs. §3: findings from the lab. **§4: what is still pending.**
Every finding in §2–3 is fixed unless marked otherwise. Regression tests reference `lambda/tests/test_workflows.py`
(Python) and `guest/tests/FsxnDr.Tests.ps1` (Pester).

## 1. Architecture

### A-1 G-01 was detected, not prevented — **Critical** → redesigned
v0.2 relied on a guest boot-guard (no persistent logins on the source) and a Lambda check that ran
*after* boot. If anyone re-added a persistent iSCSI login on the source, every drill replica would
log in with the production IQN at boot and mount the production NTFS volumes read-write before any
post-launch code ran. The Lambda would detect it, but only after the damage.

**v0.3:** prevention at the network layer, independent of guest configuration:
1. Every DRS-launched instance boots in the **isolated SG** (HTTPS only, no iSCSI egress).
2. `prepare` builds clones (drill) or fences + rotates the production IQN (recovery).
3. Guest `identity` phase sets the unique IQN (`drill-<id>` / `<host>-<id>`) — still no iSCSI path.
4. `open_network` (Lambda, re-derives the mode) adds the drill-iSCSI SG or switches to the prod SG.
5. Guest `attach`; `finalize` re-checks sessions and **re-isolates** the instance on any surprise.

The lab later showed the isolated SG alone was **not** sufficient (L-17): the kernel initiator kept
retrying inherited logins with the production IQN and connected once iSCSI opened. Final design adds
a reboot-while-isolated in the post-launch trigger and a `verify_sessions` gate before disk work.

### A-2 Boot-guard, manifest export and owner parameter removed — **Simplification**
With A-1 and IQN rotation, the guest-side boot-guard is redundant, and it was the most fragile and
invasive part: scheduled tasks, services forced to Manual, non-persistent logins on production,
an SSM dependency on every production reboot (a fail-closed outage risk), instance write access to
Parameter Store, and gaps G-24/G-27. **Production servers now need no changes** beyond the DRS agent.
- LUNs are discovered on ONTAP (LUN maps of igroups containing the host IQN).
- iSCSI endpoints are discovered on ONTAP (`data_iscsi` LIFs).
- Drive letters: Windows restores them from MountedDevices (clones keep the partition GUIDs); the
  host record can enforce `volumes: {label: letter}` explicitly.
- Instance profiles lost all Parameter Store permissions.

### A-3 Single Lambda-owned host record — **Simplification**
`/drs-fsxn/host/<HOST>` replaces the manifest, the owner parameter and the per-host config.
`register_source` validates it against ONTAP (the IQN must map LUNs; multi-volume hosts must name a
consistency group). Per-host options (`allowFenceStop`, `snapshotSelection`, `services`, `volumes`,
`consistencyGroup`) live there, so the DRS launch action only passes `InstanceId` — no `SSM_STORE`
parameter workaround.

### A-4 Persistent logins on DR instances — fixes G-24
Because each DR instance has a unique IQN that only ONTAP authorises, logins are now persistent.
Drill and recovery instances re-attach after a reboot.

### A-5 Considered, not changed
- **DRS vs. EBS snapshots for C:** C: holds only OS and binaries. AWS Backup/DLM snapshots + a launch
  template would remove the DRS agent and staging area, at the cost of a coarser RPO for C:. Keep
  DRS (customer requirement); worth raising if cost or agent footprint matters.
- **Lambda in VPC needs NAT/VPC endpoints** for DRS/EC2/SSM/SNS/Secrets APIs. The lab uses one NAT in
  the DR AZ; production should use interface endpoints. They give security and resilience, not a lower
  cost (GAPS G-07).
- **Lab sizing (cost review 2026-11-15):** source `t3.large` (same 2 vCPU / 8 GiB as m6i.large, −37 %
  Windows on-demand) with a 35 GiB C: (was 60); one NAT in the DR AZ. Initial sync is bound by the
  **source CPU** (agent compression/encryption, ~13 MB/s at ~80 % CPU, L-26), not by the replication
  server (t3.medium did not help over t3.small). The smaller disk is what shortens the sync. t3.xlarge
  was rejected: +34 % cost, lower network/EBS bandwidth than m6i.large.
- **ONTAP TLS verification** is off (FSxN self-signed cert). Install a CA-signed cert and set
  `ONTAP_VERIFY_TLS=true` in production.
- **CHAP** is not configured (FSxN default). Unique IQNs plus SGs are the access control. After
  incident L-17, CHAP on production initiators is **recommended** (§4).

## 2. Bugs fixed

| # | Sev | Finding | Fix | Test |
|---|-----|---------|-----|------|
| B-1 | High | Recovery retry failed: after a successful `prepare`, the manifest pointed to this instance → "already points to this instance" | Idempotent path when the host record already names this instance + IQN; also handles "rotated but record not written" | `test_retry_after_success_is_idempotent`, `test_retry_after_rotation_before_record_update` |
| B-2 | High | Drill retry flagged its **own** sessions as a G-01 violation | Only sessions with an IQN other than the assigned one are violations | `test_drill_retry_is_idempotent_even_with_own_sessions`, `test_unexpected_sessions_allows_assigned_iqn` |
| B-3 | High | `matchDrsPit` on multi-volume hosts used scheduled snapshots taken at different instants (breaks G-09) | Ignored for multi-volume hosts unless `allowInconsistentSnapshots`; CG snapshot used | `test_match_drs_pit_ignored_for_multi_volume` |
| B-4 | High | PIT selection could pick another drill's `drl_*` snapshot; that drill's teardown would then fail (snapshot busy) | `drl_*` snapshots excluded | `test_pick_snapshot_for_pit_ignores_other_drills` |
| B-5 | High | LUN lookup used `serial_number=` as an ONTAP query; serials can contain `*`, `|`, `!` (query operators) | Discovery by igroup/LUN map, serial handled client-side | `test_luns_for_iqn_filters_serials_client_side` |
| B-6 | High | During a real recovery, a running drill's clone LUN could be resolved instead of production | Discovery via production igroups; `drl_*` volumes excluded | `test_drill_clone_never_selected_during_recovery` |
| B-7 | Medium | Guest CloudWatch output (`CloudWatchOutputConfig`) needs instance `logs:*` permissions; not granted | `guest_logs` policy on the recovery role | `terraform validate` |
| B-8 | Medium | Lambda zip included tests (`archive_file` excludes don't recurse into dirs) | Package moved to `lambda/src` | — |
| B-9 | Medium | Manifest could exceed the 4 KB Standard parameter limit | Host record written with `Tier=Intelligent-Tiering` | — |
| B-10 | Medium | AWS Tools' `ParameterNotFound` exception message didn't match the check → missing parameter treated as "SSM unreachable" | Code path removed (A-2) | — |
| B-11 | Medium | Drive-letter conflicts between plan disks (e.g. swapped D/E on clones) threw instead of resolving | Pure `Get-FsxnLetterPlan`: remove then assign; error only for non-FSxN conflicts | Pester `Get-FsxnLetterPlan` |
| B-12 | Medium | Disk matching relied only on `SerialNumber`; no fallback, MPIO duplicates not detected | `Test-FsxnDiskSerial` also matches the NAA id (`600a0980`+hex) in `UniqueId`; >1 match = MPIO error | Pester `Test-FsxnDiskSerial` |
| B-13 | Medium | `set_security_groups` used `NetworkInterfaces[0]` (order not guaranteed) | Select the ENI with `DeviceIndex == 0` | — |
| B-14 | Medium | Services that started at boot without their disks were only `Start`ed (already running) | `Restart-FsxnService` restarts running services | — |
| B-15 | Medium | Finalize/OpenNetwork via `aws:invokeLambdaFunction` doesn't reliably fail the step on a function error | Single `aws:executeScript` invoker for every Lambda call; raises on `FunctionError` | rendered doc compiles |
| B-16 | Medium | DRS initialization / replication template not checked; agent install fails obscurely | `install-drs-agent.sh` checks and explains | — |
| B-17 | Low | Lab bootstrap raced the user-data hostname rename (IQN derived from the hostname) | Wait for `COMPUTERNAME == HOST` before MPIO | — |
| B-18 | Low | `source_server_id` JMESPath was fragile (FQDN/case) and could pick a disconnected server | jq: short hostname, case-insensitive, excludes `DISCONNECTED` | — |
| B-19 | Low | Teardown on *every* EC2 termination did ONTAP work before checking | Early return when no `drl_<id>` resources exist | `test_teardown_noop_when_nothing_exists` |
| B-20 | Low | Recovery-instance lookup retried for 150 s (unnecessary; the action starts after DRS registers it) | 4 × 15 s | — |
| B-21 | Low | Plan targets were not validated in the guest | IPv4 validation in `ConvertFrom-FsxnPlan` | Pester |
| B-22 | **High** | The failure path contained **any** instance it could not classify: an AttachLuns run started by mistake for a non-DRS instance (e.g. a production server) failed prepare, and `finalize` then swapped that instance's SGs to the isolated SG, causing a production outage. Found while preparing T-06d | Containment only touches DRS recovery instances; unknown instances are left untouched (if DRS is unreachable they are still classified/isolated as before) | `test_failure_never_isolates_a_non_drs_instance`; live T-06d |

## 3. Lab findings (2026-11-14/15, ap-southeast-1)

Found while deploying the lab and running 7 drills and a real recovery.

| # | Sev | Finding | Fix |
|---|-----|---------|-----|
| L-1 | High | `aws_availability_zones` returned opted-in **Local Zones** first (bkk, mnl); NAT gateway and gp3 unavailable there | Filter `zone-type = availability-zone` |
| L-2 | Medium | FSx API requires `JunctionPath` for RW volumes even when only used for SAN | `junction_path = "/<vol>"` |
| L-3 | **Critical** | Inline `route` blocks in `aws_route_table` make Terraform delete the routes Multi-AZ FSxN injects for its floating endpoints → Lambda loses the ONTAP management endpoint (G-07) | NAT routes moved to `aws_route`; route tables have no inline routes (imported without changes) |
| L-4 | High | Run Command exit code **3010 re-runs the step after reboot** → MPIO step rebooted the instance 16 times; looked like a "stuck" command | No 3010; the caller reboots via the EC2 API and verifies the boot time (`reboot_and_wait`) |
| L-5 | **Critical** | ONTAP iSCSI session field is `connections[].initiator_address.address`, not `.ip` → G-01 detective check and finalize containment never matched anything. Unit tests passed because the fixtures encoded the same assumption | Field fixed, fixtures changed to the real ONTAP shape (verified from a live response) |
| L-6 | High | Agent `--devices \\.\PHYSICALDRIVE0` did not match the installer's `\\?\PhysicalDrive0` → boot disk replicated **twice**; `c:0` is rejected | `--devices \\?\PhysicalDrive<n>` → exactly one replicated disk (G-04 validated) |
| L-7 | Info | Real LUN serials look like `lWB4B?a0sW/n` (contain `?` and `/`) | Confirms B-5 (client-side serial matching) |
| L-8 | Info | `Install-WindowsFeature Multipath-IO` takes ~15–17 min on a fresh Windows Server 2022 image | `run_doc` waits up to 30 min |
| L-9 | Info | Account-wide DRS replication template belongs to another user | Per-server `update-replication-configuration` (DR subnet, private routing) instead of changing the template |
| L-10 | High | Replication stalled `FAILED_TO_AUTHENTICATE_WITH_SERVICE`: the account's DRS service roles (replication/conversion server, recovery instance, recovery instance with launch actions) had been **deleted**; instance profiles were empty. Network was fine (replication server log: endpoint reachable) | Recreated the 4 roles (`/service-role/`, EC2 trust, AWS-managed DRS policies) and re-ran `aws drs initialize-service`; add a pre-flight role check to `install-drs-agent.sh` |
| L-11 | High | DRS `DYNAMIC` parameter value `InstanceId` is rejected at run time (`('drs-fsxn-AttachLuns','InstanceId','InstanceId')`); the real value is undocumented. Failure was safe: instance stayed isolated, nothing changed | Post-launch action is now an **SSM Command trigger** on the launched instance: reads its ID from IMDS, starts the Automation, waits, returns its result. No DRS parameters |
| L-12 | Low | `Start-SSMAutomationExecution -Parameter` throws `InvalidCastException` with array values | Pass a plain string |
| L-13 | High | `Get-IscsiSession.IsConnected` is `False` for live MPIO sessions → guest G-01 check would never fire | Use `Get-IscsiConnection` |
| L-14 | High | The replica **inherits the source's persistent iSCSI logins** (real G-01 vector). Isolated SG blocked them: no prod-IQN session from the drill IP (T-04 evidence). They would double sessions after reboot | Identity phase clears inherited persistent targets via `iscsicli` while still isolated (parser unit-tested); `Get-IscsiTarget` de-duplicated |
| L-15 | High | ONTAP rejects `qos.policy` on FlexClone creation (918247) | Create clone, then PATCH QoS policy |
| L-16 | **High** | Teardown left the drill snapshot **locked for 12 h**: deleted clones stay in the SVM volume **recovery queue** (`volume-delete-retention-hours=12`) and pin the parent snapshot (owners `volume_clone`). CG-created snapshots must also be deleted via the CG API. Sweep never retried once clones were gone | Purge this drill's `drl_<id>_*` queue entries (exact names, poll until gone), delete CG snapshot via `/application/consistency-groups/{uuid}/snapshots`, sweep finds orphan `drl_*` snapshots with our marker. Verified live |
| L-17 | **Critical (incident)** | Drills 2 and 3 (DRS-triggered right after boot) logged in to **production LUNs as the production IQN**. Root cause (drill 3 evidence): at boot the kernel initiator (`iscsiprt`) takes over the replica's persistent logins and retries them with the node name it had at boot (`iScsiPrt` event 5 every 3 s while isolated). Removing the persistent targets, renaming the IQN (kernel WMI then reports the new name) and even restarting MSiSCSI do **not** stop those retries; once `OpenNetwork` allowed iSCSI, a retry succeeded (`InitiatorNodeAddress=…:app01`, `InitiatorAddress=0.0.0.0` – not our login). Windows recognised the disks and auto-mounted production D:/E:. Drill 1 escaped only because its trigger ran 2 h after boot | (1) The **post-launch trigger** removes the inherited persistent logins and **reboots while isolated** (`exit 3010`; SSM re-runs the trigger, which then starts the Automation), so no stale login exists at boot and the identity phase can rename the IQN safely (identity keeps a reboot fallback). (2) `GuestLogin` → Lambda `verify_sessions` gate before disk work (drill 3: caught it within seconds and re-isolated). (3) Failure path always re-isolates drills / checks recoveries. (4) Recommend CHAP for production initiators so ONTAP rejects a mis-named login |
| L-18 | **Critical (impact)** | The dual mounts (drill 2: ~5 min, drill 3: ~20 s) **damaged NTFS on the lab production volumes**: D: needed a spot fix, E: a full offline `chkdsk`. Detected only when scanning | Repaired (`Repair-Volume -SpotFix` / `-OfflineScanAndFix`), re-scans clean, marker data intact. Confirms G-01 is a data-loss risk, not theoretical; the reboot fix must be proven before any production use |
| L-19 | High | Drill 4: rebooting inside the Automation killed the waiting trigger command → DRS reported FAILED although the Automation succeeded | Reboot moved into the trigger itself (before the Automation starts). Drill 5: DRS `SUCCEEDED` |
| L-20 | High | Overnight the account governance job (a governance tool) stopped the source: an auto-tag Lambda adds ownership tags to new instances, a later `terraform apply` **removed them** (unmanaged tags), and untagged instances are stopped. DRS replication stalled (`AGENT_NOT_SEEN`, 3.5 h lag). DR-relevant lesson: a stopped source is also what a real recovery looks like, so drills/alerts must notice a stalled source | `extra_tags` variable merged into provider `default_tags` (tags now managed); source restarted, DRS back to `CONTINUOUS`; prod scans clean |
| L-21 | Medium | DRS allows **one recovery instance per source server**: starting a recovery runs a `CLEANUP` step that terminates a running drill instance (CloudTrail attributes it to the operator). T-29 "recovery while a drill runs" is therefore not possible; the drill's clones are removed by the EventBridge teardown (verified) | Documented; runbook: a real recovery ends any running drill |
| L-22 | High | ONTAP keeps iSCSI sessions of a force-stopped source for several minutes (still listed > 10 min after stop, igroup-less after rotation). With `allowFenceStop=false`, a recovery after a real AZ loss would fail closed on these stale sessions | Sessions from an instance confirmed `stopped/terminated/not-found` are treated as stale; IQN rotation is the fence (unit-tested, deployed). A source that is still `running` (e.g. partitioned) still requires `allowFenceStop` |
| L-23 | **High** | Failback: `reverse-replication` reuses the source server, and the agent on the recovery instance replicates **all disks incl. the iSCSI LUNs** (`d:0`, `e:0`). A failback launch would create stale EBS copies of D:/E: next to the real LUNs (duplicate disk signatures, wrong data on the drive letters). `update-replication-configuration --replicated-disks` accepts but **ignores** removing disks | Failback procedure: after `reverse-replication`, reinstall the agent on the recovery instance with `--devices \\?\PhysicalDrive<boot>` (`install-drs-agent.sh <recovery-instance>`) → `c:0` only; verify before launching |
| L-24 | Medium | Teardown: DRS leaves resources outside Terraform (source server, replication/conversion server SGs in the VPC, recovery instance records, and — even after `delete-source-server` — a staging volume, a conversion volume and recovery snapshots), the Lambda writes the host record, and the ONTAP consistency group can block FSx volume deletion | Documented teardown sequence (TEST-PLAN §1); new Lambda `lab_cleanup` action deletes the CG; leftover DRS EBS volumes/snapshots deleted by tag |
| L-25 | Low | Status page live test: ONTAP `/cluster/nodes` returns no records on FSxN (even as `fsxadmin`); the collector also assumed 1 session per target (orchestrator default is 2) and read the host record's label → letter map as ONTAP volumes | Node names from LIF home nodes; defaults aligned; volumes from LUN maps (status-page S-2) |
| L-26 | Medium | Sizing retest (account 2): t3.large source + t3.medium replication server synced the 35 GiB C: at **~13 MB/s** (vs ~17 MB/s for m6i.large + t3.small on 60 GiB). The source ran at ~80 % CPU during initial sync, so the **source CPU (agent compression/encryption) is the bottleneck**, not the replication server. With t3 unlimited mode, sustained sync accrues surplus CPU credits | Initial sync time comes from the smaller disk, not the instance type. For production, size the source for the agent's CPU during sync (non-burstable, or accept the surplus credits) |
| L-27 | **High** | Account 2 drill 1: the post-launch trigger was denied `ssm:StartAutomationExecution`. SSM now authorizes the call against the automation **definition**, the **document** and the new **execution** (`automation-execution/*`), and the policy only allowed the definition (it worked in account 1 a day earlier). The drill failed closed (still isolated, no FSxN access), but DRS marks the post-launch action FAILED. After the fix, IAM took **~5 min** to take effect for the instance role, although the policy simulator reported "allowed" at once | `recovery_trigger` policy allows all three ARNs; all must match, so it stays pinned to the attach document. Re-ran the trigger on the same drill instance: SUCCESS. Pre-flight check for production: simulate `StartAutomationExecution` as the recovery role |
| L-28 | Medium | The drill launched as **c5.xlarge**: DRS creates its launch template with c5.xlarge, and right-sizing `NONE` keeps it, so drills and recoveries did **not** follow the source type (t3.large) | `configure-drs.sh` sets `InstanceType` to the source's type (`INSTANCE_TYPE` overrides) |
| L-29 | Info | Drill duration (account 2, 35 GiB C:): DRS snapshot 1 s, **conversion 15.2 min**, launch 1.3 min, Windows first boot until SSM online 4.7 min, DRS dispatch of the post-launch action 1.7 min, trigger (clear logins + reboot) ~3 min, attach Automation **2.5 min** (Prepare/CG snapshot + clones 40 s, IQN 12 s, open SG 13 s, login 11 s, verify 13 s, attach + disk report 47 s, finalize 13 s). About 85 % of a drill is DRS conversion and Windows boot | Reduce our part further only if it matters: the reboot (~3 min) is required for G-01; each SSM step costs ~10 s of dispatch overhead |
| L-30 | Medium | Every source reboot puts DRS replication into `RESCAN` (35 GiB re-read, ~8 min) before `CONTINUOUS`; RPO is degraded while it runs. 3 reboots kept exactly 1 replicated disk (T-02) | Expected DRS behaviour: schedule patch reboots outside drill windows; monitor replication state (P-7) |
| L-31 | Low | Status page during a real path failure (T-18a) still showed 4/4 for ~1 min: it reads sessions from ONTAP, which keeps a dead session until its own timeout (like L-22). The host had already failed over | Documented (status-page S-5); a host-side path count would need a frequent guest report |
| L-32 | Low | Publishing the guest disk report inside GuestAttach added ~76 s to the post-launch action (AWSPowerShell import) | Attach now schedules the report as a detached one-off task (`Start-FsxnDiskReport`) |
| L-33 | **High** | T-08c: with AZ-A cut off (NACL), the Lambda could not reach the ONTAP management endpoint: its floating IP is routed to FSxN's ENI in the active AZ. In a real AZ-A outage FSxN fails over and the endpoint moves to AZ-B, but drills/recoveries started inside that window failed closed immediately. The DR side itself (SSM, AZ-B NAT, iSCSI via the AZ-B LIF) kept working | `OntapClient` retries **GETs** on connection errors for up to 150 s (prepare starts with GETs, so it waits for the endpoint before changing anything); writes never retry. Runbook: if FSxN has not failed over, re-run the post-launch action after it has |
| L-34 | Medium | ONTAP keeps the sessions of a **partitioned but running** host for ~12 min (both endpoints). Until they expire, a recovery with `allowFenceStop=false` fails closed; afterwards it rotates the IQN **without stopping** the source (rotation is the fence; the old host sees 0 LUNs after the partition heals) | By design (G-23). Runbook: decide `allowFenceStop` before a real recovery; after a partition-style recovery, stop the old source (the status page warns) |
| L-35 | Low | `terraform apply -target=<lambda>` also applied its dependency, the FSx file system, and reverted a manual throughput change (another failover cycle) | Make manual changes through Terraform variables, or `-refresh-only` first |

## 4. Pending

### 4.1 Before production use
| # | Item | Why | Ref |
|---|------|-----|-----|
| P-1 | Enable **CHAP** for production initiators | Defense in depth for G-01: ONTAP rejects a login using the production IQN without the secret. The incident (L-17/L-18) showed the data-loss impact | GAPS G-01 |
| P-2 | Remaining lab tests: T-13 (single-volume host), T-17c (restricted operator identity); everything else passed 2026-11-15 | Small residual risk | TEST-PLAN §2 |
| P-3 | More drills against the real workload | The G-01 fix held in 5 lab drills across 2 accounts, never against the real workload | L-17 |
| P-4 | Decide the fencing policy (`allowFenceStop`) and who may run a real recovery | Recovery fails closed while a running source holds sessions | G-02, G-30 |
| P-5 | Least-privilege ONTAP role for the Lambda, TLS verification, secret rotation | Verified (run 4): a custom ONTAP role cannot be created on FSx for ONTAP. The status page uses the built-in `fsxadmin-readonly` on the cluster endpoint. The orchestrator stays on `fsxadmin`: `vsadmin` is refused on QoS policies (moving QoS policy creation to onboarding is untested). TLS verify is off and secrets are not rotated (G-13 stays open for those) | G-13, A-5 |
| P-6 | VPC interface endpoints instead of NAT (production; the lab keeps one NAT in the DR AZ) | No internet egress, AZ-independent API access. Not a cost saving at small scale: ~$66–133/month for 7 endpoints vs. ~$43 per NAT | G-07 |
| P-7 | DRS replication / orchestrator alarms paging an on-call | A stalled source (L-20) or failed drill must be noticed | G-29 |
| P-8 | Runbooks: drill, recovery, failback, incident containment. Include: decide `allowFenceStop` before a recovery and stop a fenced-but-running old source (L-34); re-run the post-launch action after FSxN has failed over if ONTAP was unreachable (L-33); schedule patch reboots outside drill windows (L-30) | Operators need the fencing and containment steps | — |
| P-9 | Status page: phase 1 is merged and verified on a lab (a separate read-only status Lambda with its own read-only ONTAP user, redacted, off by default; see [run 3](revalidation-2026-11.md#run-3-hosted-status-page-on-a-lab-2026-11-17)). Access tokens are tracked in #60; until then enable it on lab/test accounts only | The page has no authentication, so the URL is the only secret | [status-page](../../status-page/README.md#pending) S-1, S-6 |
| P-10 | Onboarding pre-flight script: `drs-fsxn:host` tag, agent `--devices`, host record, IAM simulation of the trigger role (L-27), launch template type (L-28) | Each of these failed silently once in the lab | PLAN §6.2 |

### 4.2 Design limits (accepted / out of scope)
- WSFC or shared igroups: not supported (IQN rotation assumes one host per IQN).
- Crash-consistent only (G-18); Region or FSxN-level failure not covered (G-20).
- DRS allows one recovery instance per source server: a recovery ends a running drill (L-21).
- Drills need an isolated AD if smoke tests require domain services (G-11).
