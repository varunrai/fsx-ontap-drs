# fsx-ontap-drs

Disaster recovery drills and recovery for Windows EC2 servers whose **C: drive is on EBS** and whose
**data disks are iSCSI LUNs on a Multi-AZ Amazon FSx for NetApp ONTAP (FSxN) file system**.

## See it

The read-only status page running in demo mode (simulated data): a drill, a real recovery with fencing, and a
failback, with the iSCSI paths, FlexClones and post-launch pipeline updating live. Full quality:
[status-page-demo.mp4](assets/status-page-demo.mp4). Try it yourself with `python3 status-page/server.py --demo`.

![Status page demo: drill, recovery and failback](assets/status-page-demo.gif)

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

> **Do not modify or skip the reboot-while-isolated step of the post-launch trigger.**
> In the lab, a drill instance that reached the iSCSI network before this reboot **mounted the production
> LUNs and corrupted NTFS** (findings [L-17](docs/validation/evidence.md#l-17) and [L-18](docs/validation/evidence.md#l-18) in [docs/validation/evidence.md](docs/validation/evidence.md#4-lab-findings)).
> The step removes the iSCSI logins inherited from the source server and reboots the instance while it is
> still network-isolated. Any change to it needs a test that proves the drill still cannot reach production.
> A source onboarded with `--boot-login` keeps no saved logins, so its copies have nothing to remove and skip the
> reboot; the step stays in place for every other source ([docs/onboarding.md](docs/onboarding.md#boot-login)).

## Three ways to use it

| Purpose                                                                                                                                                                                                            | Entry point                                                                                                                                                                              | Guide                                      |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------ |
| **Lab**: VPC, Multi-AZ FSxN, a Windows source with LUNs, DRS, drills, recovery, failback in a fresh account                                                                                                        | `scripts/lab-up.sh`, and `scripts/lab-down.sh --yes` when done                                                                                                                           | [docs/lab-guide.md](docs/lab-guide.md)     |
| **Existing server**: reuse your Multi-AZ FSxN, VPC and Windows server                                                                                                                                              | apply `examples/existing`, then `scripts/preflight.sh`, then `scripts/onboard.sh`                                                                                                        | [docs/onboarding.md](docs/onboarding.md)   |
| **Status page**: read-only view of hosts, MPIO/iSCSI paths, drill clones, the launch pipeline and FSxN health, plus live onboarding progress and readiness checks that flag drift, for one or several file systems | `python3 status-page/server.py --demo` (simulated data, no AWS needed). An optional hosted page (off by default; no authentication in this phase, data redacted) is described in the doc | [docs/status-page.md](docs/status-page.md) |

The lab consumes the same Terraform module (`modules/orchestrator`) as a real deployment, and onboards its
source server with the same `onboard.sh`.

## Quick start

Pick the path that matches what you have. Each one links to the guide that owns the details.

### Requirements

**Run pre-requisites** `scripts/check-prereqs.sh` reports what exists and what is missing on the operator
machine and in the AWS account (tools and versions, credentials, the IAM actions your identity is allowed, DRS
state, `terraform.tfvars`), offers to install the missing tools, and re-checks:

```bash
scripts/check-prereqs.sh --region us-east-1                                                           # asks which path you are on (lab, existing server, operator)
scripts/check-prereqs.sh --region us-east-1 --mode existing --instance-id <i-...> --fsx-id <fs-...>   # also checks your server and FSxN
scripts/check-prereqs.sh --region us-east-1 --mode lab --print-policy                                 # the IAM actions the mode needs, as policy JSON
```

It changes nothing except installs you confirm, and you can rerun it after each fix. Details:
[docs/onboarding.md](docs/onboarding.md#check-the-prerequisites-first).

### A. Try the status page (2 minutes, no AWS needed)

```bash
python3 status-page/server.py --demo        # open http://127.0.0.1:8787/?demo=1 ; add &tour to cycle scenarios
```

Python 3 standard library only. Live mode (`python3 status-page/server.py`) uses your AWS credentials and reads the
Terraform outputs in `--tf-dir` (default `examples/lab`; `--tf-dir examples/existing` for your own deployment).
See [docs/status-page.md](docs/status-page.md#run-it).

### B. Build the lab in a fresh account

```bash
scripts/check-prereqs.sh --region us-east-1 --mode lab  # what exists, what is missing; offers to install tools, rerun after each fix
cp examples/lab/terraform.tfvars.example examples/lab/terraform.tfvars   # set region and creator_tag (both required)
scripts/lab-up.sh --dry-run          # print the stages, call nothing
scripts/lab-up.sh                    # terraform apply, MPIO + LUNs, DRS agent (boot disk only), onboarding
```

Multi-AZ FSxN takes about 45 minutes to create and the first DRS sync about 55 minutes: **wait until replication is
`CONTINUOUS`**, then:

```bash
scripts/drs-test.sh drill                    # start a drill, wait for the post-launch action; prints the drill instance id
scripts/drs-test.sh verify <instance-id>     # guest view: IQN, sessions, MPIO paths, disks
scripts/drs-test.sh prod-check               # production source is still healthy
scripts/drs-test.sh terminate <instance-id>  # end the drill; the FlexClones are removed
scripts/lab-down.sh --yes                    # tear everything down
```

A real recovery is `CONFIRM=yes scripts/drs-test.sh recovery`. It modifies the production igroup: read the
[safety model](docs/safety-model.md) first, and set `allowFenceStop` (`scripts/drs-test.sh settings
'{"allowFenceStop":true}'`) if the old source may still be running. Failback is in the
[lab guide](docs/lab-guide.md#failback). Watch any of this with the status page.
Full guide: [docs/lab-guide.md](docs/lab-guide.md) and [cost](docs/cost.md).

### C. Protect an existing Windows server

Before you start, check the server meets the [prerequisites](docs/onboarding.md#prerequisites): C: on EBS, every data
disk an iSCSI LUN on a **Multi-AZ** FSxN file system, SSM-managed, MPIO claiming iSCSI, two sessions per LIF, and the
host IQN mapped to its LUNs in an ONTAP igroup. You also need a Secrets Manager secret with the ONTAP credentials
(JSON with `username` and `password`).

```bash
# 0. What exists, what is missing (machine, permissions, DRS); offers to install tools, rerun after each fix
scripts/check-prereqs.sh --region us-east-1 --mode existing --instance-id <instance-id> --fsx-id <fs-id>

# 1. Deploy the orchestrator module (edit terraform.tfvars: vpc, subnets, FSxN management IP, SVM, secret ARN ...)
cd examples/existing
cp terraform.tfvars.example terraform.tfvars
terraform init && terraform apply
cd ../..

# 2. Read-only checks; stops on any FAIL
export TF_DIR=examples/existing
scripts/preflight.sh <instance-id> --fsx-id <fs-id>

# 3. Onboard: DRS agent (boot disk only), host record, locked snapshot ladder, launch settings
scripts/onboard.sh --instance-id <instance-id> --hostname <HOSTNAME> --iqn <iqn> --fsx-id <fs-id> --boot-login

# 4. Once DRS replication is CONTINUOUS, run a drill
export DRS_FSXN_HOST=<HOSTNAME> DRS_FSXN_SRC=<instance-id>
scripts/drs-test.sh drill
```

The operator who starts drills needs the module's `drs_operator_policy_arn` output attached. Several servers or file
systems on one orchestrator need `--backend <name>`. Follow the progress on the status page
(`python3 status-page/server.py --tf-dir examples/existing`, **Onboarding & readiness** tab).
Full guide: [docs/onboarding.md](docs/onboarding.md).

### Run the tests (contributors)

```bash
python3 -m unittest discover -s src/orchestrator/tests
python3 -m unittest discover -s status-page/tests
python3 -m unittest discover -s src/onboarding/tests
bash scripts/tests/run.sh            # hermetic shell tests, no AWS calls
```

Terraform, Pester and the scrub gate (`scripts/check-no-ids.sh`) are in [CONTRIBUTING.md](CONTRIBUTING.md#run-the-tests).

## Layout

| Path                    | Contents                                                                                                                                                                                                                                      |
| ----------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `modules/orchestrator/` | Terraform module: Lambda, SSM documents, EventBridge rules, IAM, SNS, isolated / drill-iSCSI / Lambda security groups                                                                                                                         |
| `modules/backup/`       | Optional Terraform module: the AWS Backup copy of the protected volumes, outside the file system ([onboarding](docs/onboarding.md#backup-copy-aws-backup))                                                                                    |
| `examples/lab/`         | VPC, Multi-AZ FSxN, Windows source, DRS replication template; calls the module                                                                                                                                                                |
| `examples/existing/`    | The module only, wired to your existing FSxN, VPC, subnets and secret                                                                                                                                                                         |
| `src/orchestrator/`     | Lambda source (package `drs_fsxn`) and its unit tests                                                                                                                                                                                         |
| `src/guest/`            | `FsxnDr.ps1` Windows library and Pester tests                                                                                                                                                                                                 |
| `src/onboarding/`       | Preflight evaluation logic and tests                                                                                                                                                                                                          |
| `scripts/`              | `check-prereqs`, `lab-up`, `lab-down`, `preflight`, `onboard`, and the lab and DRS helper scripts; hermetic tests in `scripts/tests/`                                                                                                         |
| `status-page/`          | Read-only status page (Python stdlib server plus a vanilla JS page), with tests; also the code of the optional hosted status Lambda (off by default, unauthenticated in this phase, redacted; see [docs/status-page.md](docs/status-page.md)) |
| `assets/`               | Media used in this README (status page demo)                                                                                                                                                                                                  |
| `docs/`                 | Architecture, workflow (what Terraform deploys, what each script does), safety model, onboarding, lab guide, status page, cost; `docs/validation/` holds the lab evidence log                                                                 |

## Not supported

- **Single-AZ FSxN.** Multi-AZ is mandatory; `preflight` fails on anything else.
- **Cross-Region DR and FSxN-level failure** (for example SnapMirror to another file system). Multi-AZ FSxN
  covers the loss of an Availability Zone only. This is a scope decision, not a gap
  ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180)).
- **VSS-consistent snapshots.** Drill clones are crash-consistent (consistency-group snapshots for several volumes).
- **WSFC and shared igroups.** One host per IQN.
- **A server whose LUNs span file systems.** One orchestrator can serve several file systems, and several servers can
  share one, but each server's LUNs are on one file system ([#240](https://github.com/varunrai/fsx-ontap-drs/issues/240),
  on hold). See [onboarding](docs/onboarding.md#several-file-systems-on-one-orchestrator).
- **Linux guests.** Windows Server only.
- **On-premises servers.** EC2 Windows servers only.

## Status

- **Validated in a lab.** Drills, a real recovery including a network partition with the old source still
  running, failback, iSCSI path loss and FSxN HA failover under I/O, in two AWS accounts.
- **Re-validated after the refactor (2026-11).** Live runs on the refactored repository: `lab-up`, `onboard`
  (idempotent rerun), a drill, a real recovery (fencing the old source) and a clean `lab-down` (the first run found
  defects, which were fixed and confirmed in the second), then the hosted status page, the ONTAP roles and the
  scoped IAM tags. The later attach-time and fencing changes were measured in further lab runs
  ([L-37](docs/validation/evidence.md#l-37) to [L-42](docs/validation/evidence.md#l-42)).
  The record, the findings and what was not covered are in
  [docs/validation/evidence.md](docs/validation/evidence.md#5-post-refactor-re-validation-2026-11).
- **Locked restore points and the AWS Backup copy ([#180](https://github.com/varunrai/fsx-ontap-drs/issues/180))**
  were validated in lab run 9 (2026-12, [#188](https://github.com/varunrai/fsx-ontap-drs/issues/188)): the
  retention floor, a drill from the newest locked snapshot, the ransomware anomaly check, restores in 3 to 4 s on
  ONTAP and the AWS Backup restore test. The run found two bugs, both fixed; the record is in
  [docs/validation/evidence.md](docs/validation/evidence.md#6-locked-restore-points-and-the-aws-backup-copy-2026-12).
  They need the host's LUNs in one volume: ONTAP
  cannot lock snapshots on consistency-group members, so a multi-volume host relies on the AWS Backup copy
  ([#196](https://github.com/varunrai/fsx-ontap-drs/issues/196)).
- **One orchestrator for several file systems and SVMs ([#125](https://github.com/varunrai/fsx-ontap-drs/issues/125))**
  was validated in lab run 10, and drills and a recovery on DRS's OPTIMAL launch mode in lab run 11
  ([#244](https://github.com/varunrai/fsx-ontap-drs/issues/244)); records in
  [evidence sections 7 and 8](docs/validation/evidence.md#7-several-file-systems-and-svms-on-one-orchestrator-2026-12).
- **Open work** is tracked as [GitHub issues](https://github.com/varunrai/fsx-ontap-drs/issues), including the
  hardening items (CHAP for production initiators, CA-signed TLS for ONTAP, a narrower orchestrator ONTAP role).
  See also [SECURITY.md](SECURITY.md).

## Documents

- [docs/architecture.md](docs/architecture.md): scope, why it works, post-launch workflow, components, orchestrator code layout
- [docs/workflow.md](docs/workflow.md): what Terraform deploys, what each script does, the launch pipeline step by
  step, and the reference tables (scripts, Lambda actions, module inputs)
- [docs/safety-model.md](docs/safety-model.md): the control layers and fail-closed rules
- [docs/onboarding.md](docs/onboarding.md): onboard an existing server
- [docs/lab-guide.md](docs/lab-guide.md): the end-to-end lab
- [docs/status-page.md](docs/status-page.md): the status page
- [docs/cost.md](docs/cost.md): what costs money
- [docs/validation/evidence.md](docs/validation/evidence.md): the evidence from the lab validation; open work is in the [issues](https://github.com/varunrai/fsx-ontap-drs/issues)
- [status-page/README.md](status-page/README.md): the status page's data sources, derived state and JSON schema
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md)

## License

MIT, see [LICENSE](LICENSE).
