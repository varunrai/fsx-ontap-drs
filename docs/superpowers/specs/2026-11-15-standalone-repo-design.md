# fsx-ontap-drs: standalone repository design

Status: draft for approval. Date: 2026-11-15.

## 1. Intent

Move the working folder `drs-fsxn-iscsi-dr` (today inside a scratch-pad of another repository) into this
repository and shape it for two audiences at once:

- **Reference / customer conversations:** someone can stand up the whole thing in a fresh AWS account,
  watch a drill and a recovery, and understand why it is safe.
- **Real deployment:** an engineer can point the orchestrator at an existing Multi-AZ FSx for NetApp
  ONTAP file system and onboard an existing Windows server whose data disks are iSCSI LUNs.

The solution itself (AWS DRS for the boot disk, FSxN for data, a drill-aware post-launch action that
fails closed) is built and lab-validated in two accounts. This work is **restructuring, onboarding and
publishing**, not redesigning the safety model.

## 2. The three purposes

1. **End-to-end lab:** VPC, Multi-AZ FSxN, a Windows source with iSCSI LUNs, DRS, drills, recovery, failback.
2. **Onboard an existing server:** reuse an existing Multi-AZ FSxN, VPC and server. FSxN must be Multi-AZ.
3. **Status page for DRS:** read-only view of hosts, MPIO/iSCSI paths, drill FlexClones, the launch pipeline
   and FSxN health.

## 3. Goals, non-goals, anti-goals

**Goals**
- The lab is one command to bring up and one to tear down, including the DRS-created leftovers that block
  `terraform destroy`.
- Onboarding an existing server is a documented path: `preflight` -> deploy orchestrator -> `onboard` -> drill.
- What the lab proves is what ships: the lab consumes the same Terraform module as a real deployment.
- A new reader understands the problem, the architecture and the safety model from the README and `docs/`
  without reading the lab logs.
- CI on every PR: Python unit tests, Pester tests, `terraform fmt -check` and `validate`.

**Non-goals (stated in the README as unsupported)**
- Single-AZ FSxN, cross-Region DR, FSxN-level failure (SnapMirror), VSS-consistent snapshots, WSFC / shared
  igroups, Linux guests.
- A hosted, authenticated status page (roadmap only; v1 stays local and read-only).

**Anti-goals (a failure even if it technically works)**
- Losing or weakening any safety control: isolated SG at launch, reboot-while-isolated, IQN rotation,
  `verify_sessions` gate, fail-closed mode detection. The `README` warning that the reboot step must not be
  skipped stays prominent.
- Any AWS account ID, instance ID, ARN, email, or other identifying value in code, docs, issues or history.
- Lab convenience (admin fsxadmin secret, NAT, open RDP CIDR) leaking into the production module defaults.

## 4. Constraints

- The repo is `varunrai/fsx-ontap-drs`; it already has an MIT LICENSE and a `.gitignore`.
- **History starts fresh.** The source folder's history contains account and instance IDs. Files are copied
  in, scrubbed, and committed as new history. Nothing is merged from the old repo.
- Workflow rules for this repo: issue (with labels) before work, a branch per issue, PR to `main`, merge,
  delete branch, close issue. Commits are authored by the user, not Claude. No PII anywhere.
- Existing tests must keep passing after the move: 49 Lambda, 15 status-page, 15 Pester.
- Lab behaviour must be re-validated once after the Terraform refactor (a drill and a recovery at minimum),
  because variable and output names change.

## 5. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| **A (chosen)** | Reusable Terraform module plus `examples/lab` and `examples/existing` | Real refactor and re-validation; lab proves the shipped code |
| B | Keep flat root, add `create_lab = false` with `count` guards | Least work; lab conditionals spread through the code, production users read lab code |
| C | Two repositories (lab and product) | Cleanest split; doubles maintenance and the lab drifts from what it proves |

Chosen: **A**, because the audience is both, and a lab that consumes the shipped module is the strongest
evidence that the module works.

## 6. Target layout

```
modules/orchestrator/     Lambda, SSM documents, EventBridge, IAM, SNS, isolated and drill-iSCSI SGs
examples/lab/             VPC, Multi-AZ FSxN, Windows source, DRS replication template -> calls the module
examples/existing/        the module only, wired to an existing FSxN, VPC, subnets and secret
src/orchestrator/         Lambda source (package drs_fsxn) and its tests
src/guest/                FsxnDr.ps1 and Pester tests
status-page/              server.py, collector.py, web/, tests (as today)
scripts/                  lab-up, lab-down, preflight, onboard, plus the existing lab scripts
docs/                     architecture, safety-model, onboarding, lab-guide, status-page, validation/
.github/workflows/        CI
```

`docs/validation/` receives the current GAPS, REVIEW and TEST-PLAN as an evidence log, scrubbed of IDs.
`docs/superpowers/` holds design and plan documents.

## 7. Decisions

**Module boundary (my call, builder to confirm against the code).** Inside the module: Lambda and log
groups, the SSM documents (attach, trigger, disk report), EventBridge rules (termination teardown, sweep),
SNS and the error alarm, the Lambda, automation and recovery IAM roles, and the isolated, drill-iSCSI and
Lambda security groups. Lab only: VPC, subnets, NAT, FSxN file system, SVM and volumes, the generated
`fsxadmin` secret, the Windows source instance and its role, `lab_setup` SSM document, RDP security group.
The module takes existing VPC, subnet, FSxN, SVM and secret identifiers as inputs.

**Existing-server onboarding (decided).**
- `preflight` checks, read-only, with a pass/fail report: FSxN deployment type is Multi-AZ; the server has MPIO
  claiming iSCSI; the host IQN maps LUNs in an igroup; multi-volume hosts have an ONTAP consistency group;
  two iSCSI LIFs are reachable; the DRS agent state if present.
- `onboard` installs the DRS agent boot-disk-only, writes the host record through the existing
  `register_source` action, configures the launch template and trigger, and offers a first drill.
- The production server needs no change beyond the DRS agent (existing design decision A-2).

**Status page (decided).** Local, read-only, stdlib server using the AWS CLI. It stays as is for v1, with its
demo mode as the entry point for people without a lab. Hosting is a roadmap item.

**Lab teardown (decided).** One script performs the manual steps now listed in the test plan (terminate DRS
recovery instances, disconnect and delete the source server, Lambda `lab_cleanup`, delete the Lambda-written
parameters and the DRS default security group, `terraform destroy`, report leftover DRS-tagged EBS volumes
and snapshots).

**Hardening for the production module (decided scope).** Defaults for the module must not be lab shortcuts.
The open items in the current review (CHAP for production initiators, least-privilege ONTAP role instead of
`fsxadmin`, TLS verification, alarms and runbooks, VPC endpoints option) are written as documented, optional
or follow-up work. They are tracked as issues on the new repo, not silently included in the first release.

## 8. Scope of the first release (v0.1.0)

1. Repo layout above, files moved and scrubbed, fresh history.
2. Terraform module and the two examples; lab re-validated (drill, recovery).
3. `preflight`, `onboard`, `lab-up`, `lab-down`.
4. README rewritten as a product introduction; the docs set; validation log kept.
5. CI, a cost note for the lab (Multi-AZ FSxN, NAT, instances), CONTRIBUTING and SECURITY.
6. Hardening items filed as GitHub issues, not implemented.

## 8a. Calls made after the builder check (marked as my calls, correct any)

- **Server type and access channel:** EC2 Windows servers only (matches scope S1). `preflight` and `onboard`
  run from an operator machine with the AWS CLI and use SSM Run Command, exactly as the lab scripts do today.
  Prerequisite: the server is SSM-managed (agent running, instance profile with SSM core). If it is not, the
  DRS agent install is a documented manual step and `preflight` reports it. On-premises servers are a non-goal.
- **DRS launch settings are not Terraform-owned.** DRS creates them per source server, so `onboard` (the
  existing `configure-drs` logic) sets the launch template and trigger. The lab uses the same `preflight` and
  `onboard` after `lab-bootstrap`, so the lab exercises the onboarding path. Only the account-level DRS
  replication template stays in `examples/lab`; `examples/existing` documents it as a prerequisite.
- **Module boundary mismatches** found in the code are settled by the builder and noted in the PR. The module
  takes the FSxN security group ID, SVM and secret ARN as inputs and never creates a secret.
- **Re-validation pass criteria:** plan-only checks while refactoring, then one full apply. Pass = a drill
  (production untouched, isolation reboot and `verify_sessions` gate observed, clones torn down) and a real
  recovery (old source fenced), then `lab-down` leaves nothing behind. Failback is not re-run (same recovery
  path, unchanged code). A second full cycle only if the first fails.
- **Tests and CI:** package name `drs_fsxn` and test layout are kept; only the paths move. CI runs on Ubuntu with
  PowerShell Core for Pester. Green = 49 + 15 + 15 pass, `terraform fmt -check` and `validate` pass for both examples.
- **Scrub gate:** test fixtures and docs use synthetic placeholders (`123456789012`, `i-0123456789abcdef0`,
  `example.com`); the gate allowlists exactly those.
- **Existing scripts** are kept and adapted to the new paths and output names; `lab-up` and `lab-down` wrap them.

## 9. Left to the builder

- Exact module variable and output names (keep current names where possible, per the repo guidance).
- Whether `preflight` and `onboard` are shell, Python, or Lambda actions, provided they are idempotent and
  need no new infrastructure.
- CI runner details, Terraform and provider version pins, doc wording.
- The order of the work and how it splits into issues and PRs.

## 10. Risks

- The refactor can change safety-relevant behaviour (SG wiring, IAM scoping). Mitigation: the existing unit
  tests, a diff review of IAM and SG resources before and after, and the lab drill and recovery re-run.
- A lab run costs money and about 45 minutes for Multi-AZ FSxN creation; the re-validation is not free.
- Scrubbing is by search; a missed ID would publish it. Mitigation: a grep gate for 12-digit numbers, `i-`,
  `vol-`, `s-` DRS IDs and email addresses in CI and before every push.
