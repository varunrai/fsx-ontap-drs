# Test plan

> Paths and commands in this log are as they were during validation (before the repository refactor): `lambda/`, `terraform/`, `guest/` and `ssm/` are now `src/orchestrator/`, `examples/lab/` and `modules/orchestrator/`, `src/guest/` and `modules/orchestrator/ssm/`. IDs are lab-internal references; see [README](./README.md).

> Status as of 2026-11-15. Lab: ap-southeast-1, account 2 (state at validation time).
> Gaps: [GAPS.md](./GAPS.md). Findings: [REVIEW.md](./REVIEW.md).

**Status legend:** ✅ passed in lab · 🧪 unit-tested only · ⏳ not run · n/a not applicable · 📋 out of scope

## 1. How to run

```bash
cd terraform && cp terraform.tfvars.example terraform.tfvars   # set creator_tag (+ extra_tags if governed)
terraform init && terraform apply                               # ~45 min (Multi-AZ FSxN)
cd ..
scripts/lab-bootstrap.sh            # MPIO (~20 min), LUNs, CG, lab disks, host record, marker data
scripts/install-drs-agent.sh        # boot disk only; checks DRS roles/initialisation
#   wait for DRS CONTINUOUS (~55 min for 35 GiB: ~13 MB/s, bound by the t3.large source CPU, L-26)
scripts/configure-drs.sh            # launch template (source instance type, isolated SG, DR subnet) + post-launch trigger
scripts/drs-test.sh drill           # ~28 min: DRS conversion ~15, boot ~5, trigger + reboot ~5, attach ~2.5 (L-29)
scripts/drs-test.sh verify <iid>; scripts/drs-test.sh inspect <iid>; scripts/drs-test.sh prod-check
scripts/drs-test.sh terminate <iid> # teardown via EventBridge (~40 s)
CONFIRM=yes scripts/drs-test.sh recovery
scripts/drs-test.sh settings '{"allowFenceStop":true}'
```

**Teardown** (DRS creates resources Terraform does not know about; they block `terraform destroy`):

```bash
aws drs terminate-recovery-instances --recovery-instance-ids <ids>   # + terminate a reversed AZ-B instance via EC2
aws drs disconnect-source-server --source-server-id <s-…> && aws drs delete-source-server --source-server-id <s-…>
# Lambda: {"action":"lab_cleanup","consistencyGroup":"cg_app01"}   (a CG blocks FSx volume deletion)
aws ssm delete-parameter --name /drs-fsxn/host/<HOST>               # written by the Lambda
aws ssm delete-parameters --names $(aws ssm get-parameters-by-path --path /drs-fsxn/disks --query 'Parameters[].Name' --output text)  # guest disk reports
# delete the DRS "default Replication/Conversion Server Security Group" in the lab VPC
cd terraform && terraform destroy
# afterwards: delete DRS-tagged EBS volumes/snapshots left behind (tag AWSElasticDisasterRecoveryManaged)
```

Unit tests: `python3 -m unittest discover -s src/orchestrator/tests` (68), `python3 -m unittest discover -s status-page/tests` (83),
`python3 -m unittest discover -s src/onboarding/tests` (40) and `Invoke-Pester src/guest/tests` (15).

## 2. Status

| Test | What | Gaps | Status | Evidence |
|------|------|------|--------|----------|
| T-00 | Unit tests, `terraform validate`, SSM docs render | all | ✅ | 68 orchestrator + 83 status-page + 40 onboarding Python, 15 Pester |
| T-01 | Lab baseline (LIFs, MPIO, sessions, host record) | — | ✅ | 2 LIFs, 4 sessions, 2 MPIO disks, D:/E: |
| T-02 | DRS replicates only the boot disk | G-04 | ✅ | 1 disk with `\\?\PhysicalDrive0` (L-6); still 1 disk after 3 source reboots (each triggers a ~8 min RESCAN, L-30) |
| T-03 | Drill never reaches production iSCSI | G-01 | ✅ | Drills 5–7: only `drill-<id>` IQNs from DR subnet |
| T-04 | Replica with inherited persistent logins | G-01 | ✅ | Logins cleared + reboot while isolated (L-14, L-17) |
| T-05 | Drill IQN isolation | G-03 | ✅ | Drill IQN only in `drl_<id>`; prod igroup unchanged |
| T-06 | Mode detection | G-05 | ✅ | a/b: drill and recovery detected; c: `ModeOverride=recovery` on a drill fails closed, drill re-isolated, no prod change; d: run against the prod source fails closed and leaves it untouched (B-22 fix) |
| T-07 | Services restarted after attach | G-06 | ✅ | `services=[Spooler]`: guest log shows `service Spooler (re)started` right after the 4 sessions and before `attach complete` (drill 9) |
| T-08 | Network reachability | G-07 | ✅ | a/b: Lambda→mgmt IP, drill→iSCSI only. c: deny-all NACL on the AZ-A subnet: drill in AZ-B keeps SSM, NAT egress (AZ-B NAT), iSCSI via the AZ-B LIF and writable disks; **Lambda→ONTAP mgmt times out** (L-33, GET wait added) |
| T-09 | Production impact during a drill | G-08 | ✅ | Drill clone writes capped at exactly 50 MB/s by QoS; source 8K random 70/30: 23,740 → 20,665 IOPS (−13 %), p99 6.0 → 7.1 ms. Lab ran at 128 MBps provisioned throughput |
| T-10 | Multi-volume consistency | G-09 | ✅ | Write-through writer alternating D:/E: (~25/s): both clones end at 65149 (diff 0). Without `consistencyGroup` the drill fails closed in prepare (G-09) before any clone exists |
| T-11 | Disk state and letters | G-10 | ✅ | D:/E: restored on drills and recovery |
| T-12 | Drill isolation / single launch template | G-11, G-25 | ✅ | Isolated → +drill-iscsi (drill), → prod SG (recovery); DNS reg off |
| T-13 | PIT matching | G-12 | 🧪 (lab n/a) | Unit-tested. The lab host is multi-volume, where `matchDrsPit` is deliberately ignored (G-09/G-12) unless `allowInconsistentSnapshots`; needs a single-volume host. Hourly ONTAP snapshots exist, so it is testable on one |
| T-14 | No credentials on guests | G-13 | ✅ | IAM simulator: secret readable only by the orchestrator role (recovery, source, automation: implicitDeny). Secret value absent from 79 SSM command/automation/parameter records; guest scan (C:\ProgramData\FsxnDr, SSM InstanceData) found no credentials |
| T-15 | Teardown and sweep | G-14 | ✅ | 6 teardowns incl. recovery-queue purge + CG snapshot |
| T-16 | Capacity | G-15 | ✅ | ~10 GiB random writes on a drill clone: clone used 10.38 GiB, parent unchanged; FSx SSD 2.2 → 17.7 GiB (incl. the T-09 test file and an hourly snapshot) |
| T-17 | DRS post-launch behaviour | G-17, G-26, G-28 | ✅ a/b/d · ⏳ c | Trigger replaces DYNAMIC; failures surface as FAILED; d: reboots of a drill and a recovery instance did not re-run the trigger. c needs a separate restricted IAM identity and its own drill (not run: a drill would terminate the recovery instance, L-21) |
| T-18 | MPIO during FSxN failover | G-16 | ✅ | a: active-path failure (T-18a). b: throughput 128→256 (each node offline ~7 min, 08:17–08:36Z) under 50 min of I/O on prod LUNs and drill clones: **0 I/O errors**, no second without I/O, max single I/O 2.9 s/3.4 s, 0 NTFS/disk errors |
| T-19 | Recovery: fail closed, fence, old source | G-02, G-03, G-23, G-30 | ✅ | a: fail closed; b: stop + rotation; c: old source sees 0 LUNs |
| T-20 | AZ partition (source keeps running) | G-23 | ✅ | Running source cut off from both LIFs (static ARP + NACL). A: recovery with `allowFenceStop=false` while ONTAP still listed its 4 sessions → fail closed, source untouched. ONTAP dropped the dead sessions after ~12 min (L-34). B: re-run → IQN rotated **without stopping the source**, recovery attached prod LUNs (seq 260059/260059). C: partition healed → old source logs in with old IQN, sees **0 LUNs**, writes fail: no split-brain |
| T-21 | Failback to AZ-A | G-19, G-31 | ✅ | Reverse replication (boot disk only after L-23 fix) → launch in 1a: DRS SUCCEEDED, AZ-B instance fenced, IQN rotated again, data written in AZ-B present |
| T-22 | Idempotency / retries | G-21 | ✅ | Retries after drill-1 and T-19a failures |
| T-23 | Audit evidence | G-22 | 🟡 partial | SNS + logs; no S3 report |
| T-24 | App consistency | G-18 | 📋 | |
| T-27 | DR instance reboot | G-24 | ✅ | Drill and recovery reboots: own IQN, 4 connections, D:/E: back with data, no new trigger/automation |
| T-28 | Network gate ordering | G-01, G-25 | ✅ | SG changes only after GuestIdentity in every drill/recovery |
| T-29 | Recovery while a drill runs | G-21 | n/a | DRS terminates the drill (L-21); clones torn down |

## 3. Remaining tests

**T-13 PIT matching** (needs a host whose LUNs are on one volume): `drs-test.sh settings
'{"snapshotSelection":"matchDrsPit"}'`, keep the default hourly ONTAP snapshots, drill from a DRS PIT
≥ 2 h old; the clone must come from the newest ONTAP snapshot ≤ PIT.

**T-17c operator permissions:** start a drill as an IAM identity without `ssm:SendCommand` on the
trigger document → the post-launch action fails; with the `drs-operator` policy → succeeds.

Either needs a fresh drill, which terminates a running recovery instance of the same source server (L-21).

**Fault injection that worked** (for re-runs):
| Fault | Method |
|---|---|
| Path loss to a LIF in the **same** subnet | Static ARP entry with a bogus MAC on the guest (`New-NetNeighbor … -State Permanent`); blackhole routes and Windows Firewall do not break established iSCSI connections |
| Path loss to a LIF in **another** subnet | Deny entries for the LIF IP in the subnet NACL |
| Whole-AZ network loss | Deny-all NACL associated with the AZ's private subnet (does **not** trigger an FSxN failover) |
| FSxN HA failover | Change throughput capacity (node-by-node failover/failback, ~20 min); change it through Terraform (L-35) |
| Multi-volume consistency | Write-through writer alternating `D:\seq.txt` / `E:\seq.txt` in a scheduled task |

## 4. Results log

| Date | Test | Result | Notes |
|------|------|--------|-------|
| 2026-11-14 | T-00 | ✅ | v0.3: unit tests, `terraform validate`, SSM documents render/parse |
| 2026-11-14 | T-01 | ✅ | Lab baseline. Found/fixed L-1…L-5, L-7, L-8 |
| 2026-11-14 | T-02 | ✅ | 1 replicated disk with `\\?\PhysicalDrive0`; `\\.\PHYSICALDRIVE0` replicated it twice (L-6) |
| 2026-11-14 | Drill 1 | ❌ → ✅ | DRS rejected `DYNAMIC=InstanceId` (L-11), instance stayed isolated, nothing changed. Re-run via trigger: drill attached clones. Found L-12…L-16 |
| 2026-11-14 | Drill 2 | ❌ **incident** | Inherited login retried as prod IQN after network opened; prod D:/E: mounted on drill ~5 min (L-17). Contained manually |
| 2026-11-14 | Drill 3 | ❌ contained | Same root cause despite MSiSCSI restart; new `verify_sessions` gate re-isolated within seconds. Prod NTFS damage found and repaired (L-18) |
| 2026-11-14 | Drill 4 | ⚠️ | Only drill IQN logged in; reboot inside the Automation killed the trigger → DRS FAILED (L-19) |
| 2026-11-14 | Drill 5 | ✅ | **First DRS SUCCEEDED**: trigger reboot while isolated, only drill IQN, prod untouched, prod scans clean |
| 2026-11-15 | — | ⚠️ | Governance stopped the source overnight (L-20); tags managed in Terraform; DRS back to CONTINUOUS |
| 2026-11-15 | Drills 6, 7 | ✅ | DRS SUCCEEDED; only drill IQNs; prod scans clean. 3 consecutive passes |
| 2026-11-15 | T-19a | ✅ | Recovery with source running, `allowFenceStop=false` → failed closed; prod untouched |
| 2026-11-15 | T-19b | ✅ | `allowFenceStop=true`: source stopped, IQN rotated, prod SG, prod D:/E: attached with latest data. Stale sessions (L-22, fixed) |
| 2026-11-15 | T-19c | ✅ | Restarted old source logs in but sees 0 LUNs |
| 2026-11-15 | T-29 | n/a | Recovery terminated the running drill 7 (L-21); its clones were torn down automatically |
| 2026-11-15 | T-15 | ✅ | Teardowns after drills 2–7: ~40 s each, no `drl_*` leftovers |
| 2026-11-15 | T-21 | ⚠️ → ✅ | Reverse replication also replicated the iSCSI LUNs (L-23); agent reinstalled boot-disk-only. DRS status stuck at `INITIATING` but 10-min snapshots (c:0 only) were taken. Failback launch into ap-southeast-1a: 1 EBS disk, DRS SUCCEEDED; AZ-B instance stopped by fence; igroup → `app01-<failback-id>`; D:/E: with `recovery-write` from AZ-B; scans clean |
| 2026-11-15 | Account 2 | ✅ | Redeployed in account 123456789012 with t3.large / 35 GiB C: / 1 NAT (AZ-B) / t3.medium replication server. Initial sync ~13 MB/s, source-CPU bound (L-26). Status page live-validated (S-2) |
| 2026-11-15 | Drill 8 | ⚠️ → ✅ | Trigger denied `StartAutomationExecution` (L-27), drill failed closed. After the IAM fix, re-running the trigger on the same instance: attach Automation SUCCESS in 2.5 min; drill IQN 4/4 paths, clone LUNs D:/E: (fill identical to prod), prod 4/4 untouched. Launched as c5.xlarge (L-28, fixed). Timings in L-29 |
| 2026-11-15 | T-14 | ✅ | Secret only readable by the orchestrator role; not in SSM history or on guests |
| 2026-11-15 | T-09/T-16 | ✅ | Clone writes held at the 50 MB/s QoS cap; prod −13 % IOPS, p99 +1.1 ms; clone grew by exactly what was written |
| 2026-11-15 | T-18a | ✅ | Static-ARP failure of the active (optimized) path under I/O: MPIO failover after ~34 s I/O pause, no I/O errors, path restored automatically. Blocking the non-optimized path had no effect (ALUA). Status page lagged (L-31) |
| 2026-11-15 | T-27/T-17d | ✅ | Drill reboot: disks/letters/IQN back, trigger not re-run |
| 2026-11-15 | T-02 | ✅ | 3 source reboots: 1 replicated disk, each reboot → RESCAN (~8 min, L-30) |
| 2026-11-15 | T-06c/d | ✅ | Found and fixed B-22 first (containment would have isolated a production instance) |
| 2026-11-15 | Drill 9 | ✅ | T-10 no-CG: failed closed (G-09) with nothing created; CG restored, trigger re-run: SUCCESS; T-10 seq diff 0; T-07 Spooler restarted. Disk report took 76 s after attach → now detached (L-32) |
| 2026-11-15 | T-18b | ✅ | FSxN throughput change 128→256 MBps = node-by-node failover/failback; I/O on prod and clones continued with 0 errors. A later targeted `terraform apply` reverted it to 128 (L-35, no test overlap) |
| 2026-11-15 | T-08c | ✅ / finding | AZ-B side independent of AZ-A (SSM, NAT, iSCSI). ONTAP mgmt endpoint was unreachable while AZ-A was cut off (no FSxN failover is triggered by a NACL) → L-33; ONTAP GETs now wait up to 150 s |
| 2026-11-15 | T-20 | ✅ | Partitioned running source: fail closed while ONTAP listed its sessions (~12 min); then IQN rotation without stop; after heal the old source sees 0 LUNs. Status page shows it FENCED with a "stop it" warning |
| 2026-11-15 | T-27/T-17d recovery | ✅ | Recovery reboot: recovery IQN, D:/E: + data back, trigger not re-run |
| 2026-11-15 | T-13, T-17c | not run | T-13 needs a single-volume host; T-17c a separate restricted IAM identity. Any further drill would terminate the recovery instance (L-21) |
| 2026-11-17 | Hosted status page | ✅ | Verified on a lab: routes, redaction and structure match the local server; read-only SVM-scoped ONTAP user works. See [run 3](revalidation-2026-11.md#run-3-hosted-status-page-on-a-lab-2026-11-17) |
