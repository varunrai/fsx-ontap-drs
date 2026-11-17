# Gaps, risks and open questions

> Paths and commands in this log are as they were during validation (before the repository refactor): `lambda/`, `terraform/`, `guest/` and `ssm/` are now `src/orchestrator/`, `examples/lab/` and `modules/orchestrator/`, `src/guest/` and `modules/orchestrator/ssm/`. IDs are lab-internal references; see [README](./README.md).

> Status as of 2026-11-15, after two lab runs in ap-southeast-1: account 1 (7 drills, 1 recovery, 1 failback)
> and account 2 (3 drills, 1 partition recovery, path-loss and FSxN HA-failover tests).
> Tests: [TEST-PLAN.md](./TEST-PLAN.md). Review and lab findings: [REVIEW.md](./REVIEW.md).

**Status legend**

| Status | Meaning |
|---|---|
| ✅ Closed | Mitigation built **and** proven in the lab |
| 🧪 Unit-tested | Mitigation built and unit-tested; not exercised in the lab |
| ⚠️ Open | Accepted residual risk or a production decision still needed |
| 📋 Out of scope | Not addressed in this solution |

## 1. Summary

| ID | Gap | Severity | Status | Evidence / next step |
|----|-----|----------|--------|----------------------|
| G-01 | DR instance logs in to **production** LUNs (replica of C: carries the source's iSCSI config) | Critical | ✅ Closed · ⚠️ CHAP recommended | 5 drills across 2 accounts with only drill IQNs; incident L-17/L-18 in early drills drove the fix |
| G-02 | No fencing of the old source in a real recovery | Critical | ✅ Closed | T-19a (fail closed), T-19b (stop + IQN rotation) |
| G-03 | Same IQN on source and DR instance | Critical | ✅ Closed | T-05 (drill IQN), T-19b (recovery IQN rotation) |
| G-04 | DRS agent replicates the iSCSI disks | High | ✅ Closed | T-02: exactly 1 replicated disk with `--devices \\?\PhysicalDrive<n>` |
| G-05 | Wrong or unavailable drill/recovery detection | High | ✅ Closed | Drill and recovery detected; T-06c/d: contradicting override and non-DRS instance fail closed |
| G-06 | Applications start before LUNs are attached | High | ✅ Closed · ⚠️ per workload | T-07: configured service restarted right after attach. Boot-time behaviour of the real workload still to check |
| G-07 | Network reachability (iSCSI, ONTAP mgmt endpoint, SSM) from the DR AZ | High | ✅ Closed · ⚠️ production endpoints | T-08c: AZ-B keeps SSM, egress (AZ-B NAT) and iSCSI with AZ-A cut off; ONTAP mgmt follows FSxN's active AZ → GETs wait 150 s (L-33) |
| G-08 | Drill I/O load on production FSxN | High | ✅ Closed | T-09: clone writes held at the 50 MB/s QoS cap; prod −13 % IOPS, p99 +1.1 ms |
| G-09 | Multi-volume crash consistency | High | ✅ Closed | T-10: CG snapshot clones end at the same sequence number; no CG → fail closed |
| G-10 | Windows disk state / drive letters on clones and recovered LUNs | Medium | ✅ Closed | T-11: disks online, D:/E: restored on drills and recovery |
| G-11 | Drill identity conflicts (hostname, AD, DNS) | High | ✅ Closed (network) · ⚠️ AD decision | Isolated + iSCSI-only SG, DNS registration off. Whether drills need AD is a customer decision |
| G-12 | DRS point-in-time vs. ONTAP snapshot mismatch | Medium | 🧪 Unit-tested | `snapshotSelection=matchDrsPit` (single-volume hosts only); lab host is multi-volume (T-13) |
| G-13 | ONTAP credential handling | Medium | ✅ Closed · ⚠️ TLS, rotation | T-14: secret readable only by the Lambda, absent from guests and SSM history. Status page uses `fsxadmin-readonly`; the orchestrator stays on `fsxadmin` by necessity (run 4: custom roles cannot be created, `vsadmin` is refused on QoS policies). TLS, rotation open |
| G-14 | Orphaned clones / snapshots after drills | Medium | ✅ Closed | T-15: 6 teardowns, ~40 s each, incl. recovery-queue purge + CG snapshot (L-16) |
| G-15 | FSxN capacity used by clones | Medium | ✅ Closed | T-16: clones consume only what drills write; monitor SSD and snapshot space |
| G-16 | MPIO behaviour during FSxN HA failover | Medium | ✅ Closed | T-18: active-path loss → ~34 s pause, no errors; node-by-node HA failover under 50 min of I/O → 0 errors |
| G-17 | DRS post-launch action capabilities | High | ✅ Closed | Verified in docs and lab: no drill/recovery scoping, DYNAMIC value rejected → SSM Command trigger |
| G-18 | Application-consistent (VSS) snapshots | Medium | 📋 Out of scope (v1) | Crash-consistent only |
| G-19 | Failback | Medium | ✅ Closed | T-21: reverse replication (boot disk only) + launch into AZ-A, SUCCEEDED |
| G-20 | Region-level or FSxN-level failure | High | 📋 Out of scope | Multi-AZ FSxN covers AZ loss only |
| G-21 | Concurrency, retries, idempotency | Low | ✅ Closed | Retries after failures in drill 1 and T-19a/b; DRS replaces a running drill on recovery (L-21) |
| G-22 | Audit evidence for DR tests | Low | 🟡 Partial | SNS + CloudWatch logs; S3 report not built |
| G-23 | Old source returns after failover (split brain) | Critical | ✅ Closed | T-19c (stopped source) and T-20 (partitioned, still running): old source sees 0 LUNs |
| G-24 | DR instance reboot loses its disks | Medium | ✅ Closed | T-27: drill and recovery reboots keep IQN, sessions and disks; trigger not re-run |
| G-25 | One DRS launch template for drill and recovery | High | ✅ Closed | Isolated SG at launch; Lambda opens drill-iSCSI or prod SG per re-derived mode |
| G-26 | Who runs the post-launch action, with which permissions | Medium | ✅ Closed · 🧪 operator test | Recovery profile may start only the attach Automation (needs definition, document and execution ARNs, L-27); operator without `ssm:SendCommand` not tested (T-17c) |
| G-27 | Drill replica overwrites production state | High | ✅ Closed by design | No guest-written state; host record written only by the Lambda |
| G-28 | DRS `DYNAMIC` instance-ID value undocumented | Medium | ✅ Closed | Replaced by the SSM Command trigger (L-11) |
| G-29 | Account governance stops untagged instances | Medium | ✅ Closed (lab) · ⚠️ production | L-20: governance tags now managed in Terraform. Production: check equivalent policies |
| G-30 | Stale ONTAP sessions block recovery | High | ✅ Closed | L-22/L-34: sessions of stopped hosts ignored; a partitioned running host holds sessions ~12 min, then IQN rotation fences it |
| G-31 | Failback replication includes the iSCSI LUNs | High | ✅ Closed (procedure) | L-23: reinstall the agent on the recovery instance with `--devices` boot disk before the failback launch |

## 2. What is still open

**Lab tests not run:** T-13 PIT matching (needs a single-volume host) and T-17c operator permissions
(needs a restricted IAM identity). See [TEST-PLAN.md §3](./TEST-PLAN.md#3-remaining-tests).

**Production decisions / hardening** (not lab tests):
1. **CHAP for production initiators** (G-01). Defense in depth: ONTAP rejects any login using the
   production IQN without the secret, even if a stale login slips through.
2. **Fencing policy** (G-02/G-30): who may set `allowFenceStop=true`, and whether it is the default
   for real recoveries.
3. **AD for drills** (G-11): isolated drills have no AD; smoke tests that need AD require a drill AD.
4. **ONTAP role and TLS** (G-13). Status page: `fsxadmin-readonly` (verified). Orchestrator: `fsxadmin` by
   necessity, because a custom role cannot be created and `vsadmin` is refused on QoS policies (run 4); moving
   QoS policy creation to onboarding is untested. Still open: TLS verification with a CA-signed certificate.
5. **VPC endpoints** instead of NAT for SSM/DRS/EC2/SNS/Secrets Manager (G-07): for no internet egress,
   not for cost.
6. **Governance tags / policies** in the customer account (G-29).
7. **Scope:** VSS consistency (G-18), Region/FSxN failure via SnapMirror (G-20), WSFC/shared igroups
   (not supported: IQN rotation assumes one host per IQN).

## 3. Gap details

### G-01 DR instance logs in to production LUNs (Critical)
The replica of C: carries the source's persistent iSCSI logins and IQN. At boot the Windows kernel
initiator retries those logins with the production IQN; removing the targets, renaming the IQN or
restarting MSiSCSI does not stop the retries (lab incident L-17). In drills 2 and 3 a retry connected
once iSCSI was opened, Windows mounted production D:/E: on the drill instance, and the lab production
volumes needed `chkdsk` (L-18).

**Mitigation (validated in drills 5–7):**
1. Every DRS launch boots in an **isolated SG** (HTTPS only, no iSCSI).
2. The post-launch **trigger** removes the inherited persistent logins and **reboots while isolated**.
3. The identity phase sets a unique IQN (`…:drill-<id>` or `…:<host>-<id>`).
4. Only then does the Lambda open iSCSI; the guest logs in.
5. **`verify_sessions` gate**: any session with an unexpected IQN re-isolates the instance and fails
   the action before any disk work. Every failure path re-isolates drills.

Residual risk: Windows can mount known production disks in the seconds before the gate runs if a
wrong-IQN login ever happened. **Recommend CHAP for production initiators.**

### G-02 Fencing in a real recovery (Critical)
Before touching production the Lambda checks ONTAP sessions for the old IQN:
- old source confirmed stopped/terminated → its sessions are stale (G-30); continue;
- old source running with sessions → **fail closed** unless `allowFenceStop=true` (host record or
  Automation parameter), then force-stop it;
- in all cases the production igroup IQN is **rotated** (add new, force-remove old), which removes the
  old host's LUN access even if it keeps running.

### G-03 Identical IQN (Critical)
Drill: unique IQN in a drill-only igroup mapped to clones. Recovery: IQN rotation in the production
igroup. Lab-proven for both; the IQN change works without a reboot once no stale logins exist.

### G-04 DRS replicating iSCSI disks (High)
Install the agent with `--devices \\?\PhysicalDrive<n>` (boot disk only). `\\.\PHYSICALDRIVE<n>`
replicated the boot disk twice; `c:0` is rejected (L-6). Still one disk after source reboots (T-02);
each reboot triggers a DRS `RESCAN` of ~8 min for 35 GiB (L-30).

### G-05 Mode detection (High)
Mode = `RecoveryInstance.isDrill` + `Job.initiatedBy`, re-derived at every privileged step
(`prepare`, `open_network`, `verify_sessions`). Disagreement or missing signals fail closed;
`ModeOverride` only fills a missing signal. A failed run never touches an instance that is not a DRS
recovery instance (B-22), so the Automation started against a production server by mistake is harmless.

### G-06 Applications start before LUNs (High)
The attach phase restarts the services listed in the host record once the LUNs are online (T-07).
Workloads that write to a missing path at boot (e.g. create folders on C:) need delayed start or a
dependency on the LUNs. Decide per workload.

### G-07 Network reachability (High)
- DR subnets must reach both iSCSI LIFs (TCP 3260); FSxN SG allows the prod and drill-iSCSI SGs.
- The ONTAP management endpoint is a floating IP routed only through the FSxN `RouteTableIds`; the
  Lambda subnets' route tables must be listed, and Terraform must not use inline routes on those
  tables (L-3).
- The management endpoint lives in FSxN's **active** AZ. With AZ-A cut off (T-08c) the Lambda could not
  reach it until FSxN fails over; ONTAP GETs now wait up to 150 s for it, writes never retry (L-33).
- DR instances need SSM/DRS/AWS APIs. Lab: **one NAT gateway in the DR AZ** (T-08c: DR side unaffected
  by losing AZ-A). The requirement is that DR-AZ
  egress survives the loss of AZ-A, which one NAT in AZ-B meets at half the cost of one per AZ. AZ-A egress
  goes cross-AZ and is lost if AZ-B fails, when DRS staging (AZ-B) is down anyway.
- Production: VPC interface endpoints (P-6) for `ssm`, `ssmmessages`, `ec2messages`, `ec2`, `drs`, `sns`,
  `secretsmanager`, plus a free S3 gateway endpoint (DRS agent installer, SSM agent updates).
  DRS replication already uses private IPs (`PRIVATE_IP`, no public IP) and never touches NAT.
- **Endpoints are not a cost saving in a small deployment.** ap-southeast-1 list prices: 7 endpoints ×
  2 AZs ≈ $133/month (≈ $66 in one AZ) vs. NAT ≈ $43/month per gateway. The endpoint data rate is
  $0.01/GB vs. NAT's $0.059/GB, so endpoints only win above roughly 1 TB/month through NAT. They are
  justified by having no internet egress and no NAT dependency, and are often already provided centrally
  in the customer's landing zone.

### G-08 Drill load on production (High)
Clones get the `drs_drill_qos` policy (IOPS/MBps caps) after creation (L-15). T-09: drill writes were
held at exactly 50 MB/s; production lost 13 % IOPS and p99 rose 6.0 → 7.1 ms (lab at 128 MBps). Tune
the caps to the production headroom; for full isolation, clone from a SnapMirror destination.

### G-09 Multi-volume consistency (High)
Hosts with LUNs on several volumes must have an ONTAP consistency group; drills use a CG snapshot
(fail closed otherwise, T-10). With a write-through writer alternating D:/E:, both clones ended at the
same sequence number. CG snapshots must be deleted through the CG API (L-16).

### G-10 Windows disk state (Medium)
Disks are brought online/writable; clones keep partition GUIDs so Windows restores letters; the host
record `volumes` map enforces letters. Disks are matched by ONTAP serial (NAA-id fallback).

### G-11 Drill identity conflicts (High)
Drill instances keep the production hostname and AD account. They boot isolated, get only iSCSI
egress to FSxN, and have dynamic DNS registration disabled. Drills that need AD require an isolated AD.

### G-12 Point-in-time mismatch (Medium)
`snapshotSelection=matchDrsPit` picks the newest ONTAP snapshot ≤ the DRS PIT (single-volume hosts;
multi-volume hosts always use a fresh CG snapshot). Default is `latest`.

### G-13 ONTAP credentials (Medium)
Credentials live in Secrets Manager and are read only by the Lambda; guests never see them (T-14:
IAM simulation, SSM history and guest scan). Status page uses `fsxadmin-readonly`; the orchestrator stays on `fsxadmin` by
necessity (run 4). Open: TLS verification, rotation.

### G-14 Orphaned clones (Medium)
EventBridge on EC2 termination → teardown: unmap, delete igroup and clones, **purge them from the SVM
recovery queue** (otherwise the parent snapshot stays locked 12 h), delete the drill snapshot (CG API
when CG-owned). Daily sweep removes leftovers and alerts on expired drills.

### G-15 Capacity (Medium)
Clones are thin: they grow only by what drills write (T-16: 10 GiB written → 10.4 GiB) and pin their
parent snapshot while they exist. Volume usage also includes scheduled snapshots. Monitor SSD
utilisation and snapshot space.

### G-16 MPIO during FSxN failover (Medium)
Two sessions per iSCSI LIF (one LIF per AZ). LIFs do not move in SAN mode; MPIO (ALUA) does the
failover. T-18: losing the active path paused I/O ~34 s with no errors; a node-by-node HA failover
(throughput change, each node offline ~7 min) under 50 min of I/O caused 0 I/O errors.

### G-17 DRS post-launch capabilities (High)
Verified: Command and Automation actions are supported; there is **no** drill/recovery scoping; the
`DYNAMIC` instance-ID value `InstanceId` is rejected at run time (L-11). Design: a **Command** trigger
runs on the launched instance, reboots once while isolated (G-01), starts the Automation for itself and
returns its result, so DRS marks the launch SUCCEEDED/FAILED.

### G-18 Application consistency (Medium) — out of scope
Clones and recovered LUNs are crash-consistent. VSS-integrated snapshots (SnapCenter) would be needed
for application-consistent drills.

### G-19 Failback (Medium)
DRS reverse replication from the recovery instance (agent reinstalled boot-disk-only, G-31), then a
recovery launch into the production subnet.
The LUNs never move; the launch takes the recovery path again (fence + IQN rotation). Proven in T-21;
the old AZ-B instance is not terminated by DRS and is stopped by the fence.

### G-20 Region / FSxN failure (High) — out of scope
Multi-AZ FSxN protects against AZ loss only. Future: SnapMirror to another Region plus DRS
cross-Region; the same Lambda would break the mirror for recovery and clone the destination for drills.

### G-21 Concurrency and idempotency (Low)
All steps are idempotent (retries after failures were exercised in the lab). DRS keeps one recovery
instance per source server: a recovery terminates a running drill, whose clones are then torn down
(L-21).

### G-22 Audit evidence (Low)
SNS messages and Lambda/guest CloudWatch logs record mode, job, steps and results. An S3 drill report
is not built.

### G-23 Old source returns after failover (Critical)
IQN rotation removes the old IQN from every production igroup; a returning old source logs in but sees
no LUNs: after a stop (T-19c) and after a network partition where it kept running (T-20).

### G-24 DR instance reboot (Medium)
DR instances use persistent logins with their unique IQN; after a reboot the disks, letters and IQN
return and the post-launch action is not re-run (T-27).

### G-25 Single launch template (High)
The template uses the isolated SG for every launch; `open_network` adds the drill-iSCSI SG (drill) or
switches to the production SG (recovery) after re-deriving the mode.

### G-26 Post-launch permissions (Medium)
The trigger runs with the recovery instance profile, which may start only the attach Automation
(SSM checks the automation definition, the document and the execution ARN, L-27) and pass the
automation role to SSM. The Lambda re-derives the mode from DRS for the given instance, so the
profile cannot turn a drill into a recovery. DRS sends the trigger with the operator's credentials
(`ssm:SendCommand` on the trigger document).

### G-27 Drill replica overwrites production state (High)
No guest-written state exists; the host record `/drs-fsxn/host/<HOST>` is written only by the Lambda.

### G-28 Undocumented `DYNAMIC` value (Medium)
Resolved by the SSM Command trigger (G-17).

### G-29 Account governance (Medium)
In the lab account an auto-tagger adds ownership tags; a Terraform apply removed them and a governance
job stopped the source overnight, stalling DRS (L-20). Tags are now managed via `extra_tags`. A stopped
source also looks like an outage, so DRS replication alarms should page.

### G-30 Stale sessions after stopping the source (High)
ONTAP keeps sessions of a force-stopped host for 10+ minutes (L-22), and of a partitioned but running
host for ~12 minutes (L-34). Sessions from an instance that EC2 reports stopped/terminated are treated as
stale. A running source with sessions blocks a recovery unless `allowFenceStop=true`; once its sessions
have expired, the recovery rotates the IQN without stopping it (T-20) and the status page warns to stop
it.

### G-31 Failback replicates iSCSI LUNs (High)
DRS reverse replication reuses the source server, and the agent on the recovery instance replicates
every disk, including the iSCSI LUNs. Removing disks through the API is silently ignored. Reinstall
the agent on the recovery instance with `--devices \\?\PhysicalDrive<boot>` before the failback
launch and verify that only the boot disk replicates.

## 4. Open questions for the customer

1. Workload on the server(s)? (SQL Server, file server, custom app) → G-06, G-18.
2. Number of servers, LUNs per server, LUNs per volume, total size.
3. RTO / RPO targets for C: and for data.
4. Is cross-Region DR or protection from FSxN-level failure in scope? (G-20)
5. Drill frequency and duration; do drills need AD/DNS/app clients? (G-11)
6. Acceptable production impact during drills; QoS limits? (G-08)
7. Is IP preservation required on recovery, or is a DNS update acceptable?
8. Current iSCSI setup: CHAP? Sessions per target? Any WSFC/shared igroups (not supported)?
9. FSxN ONTAP version and current snapshot policies. (G-09, G-12)
10. Who triggers recovery, and is automatic fencing (stopping the source EC2) acceptable? (G-02)
11. Existing tooling: SnapCenter, NetApp PowerShell Toolkit allowed on hosts?
12. Network: SSM via VPC endpoints or NAT? Lambda allowed in VPC? (G-07)
13. Governance/tagging policies that stop or modify instances? (G-29)
