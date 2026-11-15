# AWS DRS + FSx for NetApp ONTAP (iSCSI) – Drill-aware DR

Working folder for AWS Elastic Disaster Recovery (DRS) for Windows EC2 instances whose OS disk (C:)
is on EBS and whose data disks are iSCSI LUNs (MPIO) on a Multi-AZ FSx for NetApp ONTAP file system.

A DRS **post-launch action** (an SSM Command trigger that starts an SSM Automation) detects whether
the launch is a **drill** or a **real recovery** and fails closed when unsure:

- Every launched instance boots in an **isolated SG with no iSCSI path**; the orchestrator opens
  iSCSI only after the instance has its own unique IQN.
- **Drill** → FlexClones of the production volumes, mapped to a drill-only igroup/IQN, QoS-capped.
  Production is never modified. Clones are removed when the drill instance terminates.
- **Recovery / failback** → fence the old source (session check, optional stop, **IQN rotation** on
  the production igroup), update the host record, move to the prod SG and attach the **production** LUNs.
- Production servers need no changes beyond the DRS agent.

## Documents

| File | Purpose |
|------|---------|
| [PLAN.md](./PLAN.md) | Architecture, safety model, workflows, components |
| [GAPS.md](./GAPS.md) | **Every gap with its status**, what is still open, customer questions |
| [TEST-PLAN.md](./TEST-PLAN.md) | **Test status table**, procedures for pending tests, results log |
| [REVIEW.md](./REVIEW.md) | Design review, code bugs, lab findings, **pending items before production** |
| [status-page/README.md](./status-page/README.md) | Local read-only NOC status page (live or demo): hosts, MPIO/iSCSI paths, drill FlexClones, pipeline, FSxN health |

## Layout

```
lambda/src/drs_fsxn/  orchestrator (stdlib ONTAP REST client, mode logic, workflows, handler) — the Lambda zip
lambda/tests/         unit tests with in-memory ONTAP/AWS fakes
guest/FsxnDr.ps1      Windows library: identity + attach phases, lab helpers
guest/tests/          Pester tests for the pure guest logic
ssm/                  SSM Automation template + Lambda invoker script (trigger doc is in terraform/ssm.tf)
terraform/            lab: VPC (2 AZ), FSxN Multi-AZ, Windows source, IAM, Lambda, SSM docs, EventBridge, SNS
scripts/              lab-bootstrap, install-drs-agent, configure-drs, drs-test (test driver)
status-page/          local status page: server.py (stdlib, AWS CLI) + web/ (vanilla JS/SVG), demo scenarios
```

## Quickstart (lab)

See [TEST-PLAN.md §1](./TEST-PLAN.md#1-how-to-run). Local checks:

```bash
python3 -m unittest discover -s lambda/tests            # 49 tests
python3 -m unittest discover -s status-page/tests       # 15 tests (status collector)
python3 status-page/server.py --demo                    # status page with simulated scenarios
pwsh -c "Invoke-Pester guest/tests"                     # 15 tests (Pester 5+)
terraform -chdir=terraform init -backend=false && terraform -chdir=terraform validate
```

## Status (2026-11-15)

| Area | State |
|------|-------|
| Design, code, unit tests | ✅ Done (49 Lambda + 15 status-page Python, 15 Pester); reviewed ([REVIEW.md](./REVIEW.md)) |
| Drill path | ✅ Proven in 2 accounts: production untouched, QoS-capped clones, CG-consistent (T-03, T-09, T-10) |
| Real recovery + fencing | ✅ Proven incl. a network partition with the source still running: no split-brain (T-19, T-20) |
| Resilience | ✅ Path loss, FSxN HA failover under I/O, AZ-A cut-off, instance reboots (T-08c, T-18, T-27) |
| Failback | ✅ Proven in lab (T-21), with the boot-disk-only agent reinstall (G-31) |
| Remaining lab tests | ✅ all but 2 passed 2026-11-15 (account 2); ⏳ T-13, T-17c ([TEST-PLAN.md §2](./TEST-PLAN.md#2-status)) |
| Before production | ⏳ CHAP, fencing policy, least-privilege ONTAP role, alarms, runbooks ([REVIEW.md §4](./REVIEW.md#4-pending)) |
| Customer input | ⏳ [GAPS.md §4](./GAPS.md#4-open-questions-for-the-customer) |
| Status page | ✅ Demo and live mode validated through drills, recovery, path loss and fencing ([status-page](./status-page/README.md)) |
| Lab | **Running** in account 123456789012 (ap-southeast-1), in the post-T-20 state: APP01 recovered to AZ-B (`i-0123456789abcdef0`), old source running but fenced. Tear down per TEST-PLAN §1 |

> **Important:** the lab showed that without the trigger's reboot-while-isolated step a drill instance
> **mounts production LUNs** and corrupts NTFS (REVIEW L-17/L-18). Do not modify or skip that step.
