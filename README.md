# fsx-ontap-drs

[![CI](https://github.com/varunrai/fsx-ontap-drs/actions/workflows/ci.yml/badge.svg)](https://github.com/varunrai/fsx-ontap-drs/actions/workflows/ci.yml)

Disaster recovery drills and recovery for Windows EC2 servers whose **C: drive is on EBS** and whose
**data disks are iSCSI LUNs on a Multi-AZ Amazon FSx for NetApp ONTAP (FSxN) file system**.

> **Do not modify or skip the reboot-while-isolated step of the post-launch trigger.**
> In the lab, a drill instance that reached the iSCSI network before this reboot **mounted the production
> LUNs and corrupted NTFS** (findings L-17 and L-18 in [docs/validation/REVIEW.md](docs/validation/REVIEW.md)).
> The step removes the iSCSI logins inherited from the source server and reboots the instance while it is
> still network-isolated. Any change to it needs a test that proves the drill still cannot reach production.

## The problem

AWS Elastic Disaster Recovery (DRS) replicates EBS volumes. It cannot replicate iSCSI LUNs that live on FSxN,
and a naive launch has two dangers: the replica of C: carries the source server's iSCSI configuration, so a
drill instance can log in to the **production** LUNs; and after a real failover the old server can come back
and write to the same LUNs (split brain).

This project splits the work:

- **C: (boot disk)**: replicated by DRS. The agent is installed with the boot disk only.
- **Data LUNs**: stay on Multi-AZ FSxN, which already survives the loss of an Availability Zone. Nothing is
  copied for recovery.
- **Orchestration**: a DRS post-launch action (an SSM Command that starts an SSM Automation, which calls an
  orchestrator Lambda) decides whether the launch is a **drill** or a **real recovery**, and fails closed
  when it cannot tell.
  - **Drill**: FlexClones of the production volumes, mapped to a drill-only igroup and IQN, capped by QoS.
    Production is not modified. The clones are removed when the drill instance terminates.
  - **Recovery / failback**: fence the old source (session check, optional stop, **IQN rotation** in the
    production igroup), update the host record, then attach the production LUNs.

The production server needs no change beyond the DRS agent (boot disk only).

## Architecture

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

Every DRS-launched instance boots in an isolated security group (HTTPS only). iSCSI is opened only after the
instance has its own unique IQN. Details: [docs/architecture.md](docs/architecture.md) and
[docs/safety-model.md](docs/safety-model.md).

## Three ways to use it

| Purpose | Entry point | Guide |
|---|---|---|
| **Lab**: VPC, Multi-AZ FSxN, a Windows source with LUNs, DRS, drills, recovery, failback in a fresh account | `scripts/lab-up.sh`, and `scripts/lab-down.sh --yes` when done | [docs/lab-guide.md](docs/lab-guide.md) |
| **Existing server**: reuse your Multi-AZ FSxN, VPC and Windows server | apply `examples/existing`, then `scripts/preflight.sh`, then `scripts/onboard.sh` | [docs/onboarding.md](docs/onboarding.md) |
| **Status page**: read-only view of hosts, MPIO/iSCSI paths, drill clones, the launch pipeline and FSxN health | `python3 status-page/server.py --demo` (simulated data, no AWS needed) | [docs/status-page.md](docs/status-page.md) |

The lab consumes the same Terraform module (`modules/orchestrator`) as a real deployment, and onboards its
source server with the same `onboard.sh`.

## Layout

| Path | Contents |
|---|---|
| `modules/orchestrator/` | Terraform module: Lambda, SSM documents, EventBridge rules, IAM, SNS, isolated / drill-iSCSI / Lambda security groups |
| `examples/lab/` | VPC, Multi-AZ FSxN, Windows source, DRS replication template; calls the module |
| `examples/existing/` | The module only, wired to your existing FSxN, VPC, subnets and secret |
| `src/orchestrator/` | Lambda source (package `drs_fsxn`) and its unit tests |
| `src/guest/` | `FsxnDr.ps1` Windows library and Pester tests |
| `src/onboarding/` | Preflight evaluation logic and tests |
| `scripts/` | `lab-up`, `lab-down`, `preflight`, `onboard`, and the lab and DRS helper scripts; hermetic tests in `scripts/tests/` |
| `status-page/` | Local read-only status page (Python stdlib server plus a vanilla JS page), with tests |
| `docs/` | Architecture, safety model, onboarding, lab guide, status page, cost; `docs/validation/` holds the lab evidence log |

## Not supported

- **Single-AZ FSxN.** Multi-AZ is mandatory; `preflight` fails on anything else.
- **Cross-Region DR and FSxN-level failure** (for example SnapMirror to another file system). Multi-AZ FSxN
  covers the loss of an Availability Zone only.
- **VSS-consistent snapshots.** Drill clones are crash-consistent (consistency-group snapshots for several volumes).
- **WSFC and shared igroups.** One host per IQN.
- **Linux guests.** Windows Server only.
- **On-premises servers.** EC2 Windows servers only.

## Status

- **Validated in a lab before the repository refactor.** The solution (drills, real recovery including a
  network partition with the old source still running, failback, iSCSI path loss, FSxN HA failover under I/O)
  was exercised in two AWS accounts. The evidence log is in [docs/validation/](docs/validation/).
- **Post-refactor re-validation (2026-11) passed for the core path, with defects that are now fixed in code but not yet
  re-validated live.** A live run covered `lab-up`, `onboard`, a drill, a real recovery and `lab-down`. No release is
  tagged yet. The record and what was not covered (status page against a live lab, QoS cap) is in
  [docs/validation/revalidation-2026-11.md](docs/validation/revalidation-2026-11.md).

  | Finding | Status |
  |---|---|
  | F-1 preflight LUN and consistency-group checks | Fixed in #41; not yet re-validated live |
  | F-2 fencing host tag not set by `onboard` | Fixed in #41 and #42; not yet re-validated live |
  | F-3 DRS security group blocks `terraform destroy` | Fixed in #40; not yet re-validated live |
  | F-4, F-5 leftover listing and DRS snapshots in `lab-down` | Addressed in #40; not yet re-validated live |
  | F-6, F-7 status page and QoS cap not exercised | Open, not covered |
  | F-8 `allowFenceStop` documentation | Fixed in #43; not yet re-validated live |
- **Automated tests run in CI** on every pull request: Python unit tests (orchestrator, status page,
  onboarding), the hermetic shell tests for `scripts/`, Pester tests for the guest library, `terraform fmt -check`
  and `terraform validate` for the module and both examples, and an identifier scrub gate.
- **Open hardening items** (CHAP for production initiators, a least-privilege ONTAP role, CA-signed TLS for
  ONTAP and others) are listed in [SECURITY.md](SECURITY.md).

## Documents

- [docs/architecture.md](docs/architecture.md): scope, why it works, post-launch workflow, components
- [docs/safety-model.md](docs/safety-model.md): the control layers and fail-closed rules
- [docs/onboarding.md](docs/onboarding.md): onboard an existing server
- [docs/lab-guide.md](docs/lab-guide.md): the end-to-end lab
- [docs/status-page.md](docs/status-page.md): the status page
- [docs/cost.md](docs/cost.md): what costs money
- [docs/validation/](docs/validation/README.md): gaps, review findings and test plan from the lab validation
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)

## License

MIT, see [LICENSE](LICENSE).
