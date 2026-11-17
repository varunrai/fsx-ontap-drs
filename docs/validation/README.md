# Validation

The solution was validated in a lab before this repository was restructured (two AWS accounts: drills, a real
recovery including a network partition with the old source still running, failback, iSCSI path loss and FSxN HA
failover) and again after the refactor (2026-11, four live runs). The evidence is in [evidence.md](./evidence.md).

**Status.** The core path works: `lab-up`, `onboard`, drill, real recovery with fencing, `lab-down`. Every gap and
bug found in validation is fixed and has a regression test, except the items below.

## How to read the IDs

`G-`, `L-`, `B-`, `T-`, `F-` ids are stable names for findings. They appear in code comments and in the other
docs, and are **lab-internal references, not tickets**. [evidence.md](./evidence.md) is where each one is
defined. Paths in the evidence are as they were at the time (`lambda/`, `terraform/`, `guest/` are now
`src/orchestrator/`, `examples/lab/` and `src/guest/`). Account and instance ids are placeholders.

## Open items

Work that is still to do is tracked as GitHub issues, not in this folder.

| Item | Where |
|---|---|
| CHAP for production initiators (defense in depth for G-01) | #22 |
| TLS verification against a CA-signed ONTAP certificate; credential rotation (G-13) | #24 |
| CloudWatch alarms and operator runbooks | #25 |
| VPC interface endpoints instead of NAT, for no internet egress | #26 |
| S3 drill report for audit evidence (G-22) | #27 |
| Orphan DRS volumes after `lab-down` | #51 |
| Status page access tokens | #60 |

Not tracked as issues, because they are decisions or need a specific lab setup:

- **Lab tests never run:** T-13 (`matchDrsPit` needs a single-volume host) and T-17c (an operator identity without
  `ssm:SendCommand`). F-7 (drill QoS cap after the refactor) and F-10 (live refusal tests of the trigger guard,
  mode override and igroup checks) were not repeated either.
- **Fencing policy:** who may set `allowFenceStop=true`, and whether it is the default for real recoveries.
- **AD for drills:** isolated drills have no AD; smoke tests that need AD need an isolated drill AD.
- **Governance policies** in the customer account that stop or retag instances (G-29).
- **Orchestrator ONTAP role:** stays `fsxadmin`. A custom role cannot be created on FSx for ONTAP and `vsadmin` is
  refused on QoS policies; moving QoS policy creation into onboarding is untested.
- **Out of scope:** application-consistent snapshots (G-18), Region or FSxN-level failure (G-20), WSFC or shared
  igroups (IQN rotation assumes one host per IQN), Linux guests.

## Questions to ask a customer before onboarding

1. Which workload runs on the server (SQL Server, file server, custom app)? It decides service restarts (G-06) and
   whether crash consistency is enough (G-18).
2. How many servers, LUNs per server, LUNs per volume, and what total size?
3. What are the RTO and RPO for C: and for the data?
4. Is cross-Region DR or protection from an FSxN-level failure in scope (G-20)?
5. How often are drills run, and do they need AD, DNS or application clients (G-11)?
6. What production impact is acceptable during drills, and which QoS limits (G-08)?
7. Is IP preservation required on recovery, or is a DNS update acceptable?
8. Is CHAP in use, how many sessions per target, any WSFC or shared igroups?
9. Which FSxN ONTAP version and snapshot policies (G-09, G-12)?
10. Who triggers a recovery, and is stopping the source EC2 automatically acceptable (G-02)?
11. Is SnapCenter or the NetApp PowerShell Toolkit allowed on hosts?
12. SSM through VPC endpoints or NAT, and may the Lambda run in the VPC (G-07)?
13. Do governance or tagging policies stop or modify instances (G-29)?
