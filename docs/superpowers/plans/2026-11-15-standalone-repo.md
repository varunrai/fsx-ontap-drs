# fsx-ontap-drs standalone repository Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Publish the validated DRS + FSxN iSCSI solution as `varunrai/fsx-ontap-drs`: a reusable Terraform module, a one-command lab, an onboarding path for existing EC2 servers, and the local status page.

**Architecture:** Files are copied (not merged) from the old folder, scrubbed, and rearranged into `modules/orchestrator` (reusable), `examples/lab` and `examples/existing` (consumers), `src/` (Lambda, guest, onboarding logic), `scripts/` and `docs/`. The lab calls the same module and the same `preflight` / `onboard` scripts a real deployment uses.

**Tech Stack:** Terraform >= 1.5 (aws ~> 6.0, random ~> 3.6, archive ~> 2.4), Python 3.12 stdlib + unittest, PowerShell 7 + Pester 5, bash + AWS CLI + jq, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-15-standalone-repo-design.md`

## Global Constraints

- Old folder (read-only source): `/home/varun/Sources/aws-fsxn/scratch-pad/drs-fsxn-iscsi-dr`, referred to as `OLD`. New repo: `/home/varun/Sources/fsx-ontap-drs`, referred to as `NEW`.
- Fresh history. Never copy `.git`, `terraform/.terraform*`, `terraform.tfstate*`, `terraform.tfvars`, `tfplan`, `scripts/.launch-action-id-*`, `__pycache__`.
- No AWS account ID, instance/volume/DRS-server ID, ARN, email or hostname of a real environment anywhere. Synthetic placeholders only: `123456789012`, `i-0123456789abcdef0`, `s-0123456789abcdef0`, `example.com`.
- Per the user's workflow: for each task create a GitHub issue **with labels** first, work on a branch named `<type>/<issue#>-<slug>`, commit, push, open a PR to `main`, merge, delete the branch, close the issue. Document actions and reasons in issue comments. Issue and PR text carries no PII.
- Commits are authored by the configured git user (Varun Seth). **No `Co-Authored-By` or other Claude attribution line in any commit or PR body.**
- Do not weaken a safety control: isolated SG at launch, reboot-while-isolated trigger, IQN rotation, `verify_sessions` gate, fail-closed mode detection. Keep the README warning about the reboot step.
- Module defaults must not be lab shortcuts (`ontap_verify_tls` defaults to `true`; no RDP rule; no generated secret).
- Keep existing variable and output names where possible. Run `terraform fmt` before finishing Terraform edits.
- Test counts to preserve: 49 Lambda, 15 status-page, 15 Pester.

## Review Focus

1. Single-AZ FSxN passed to `preflight`: must fail, naming the deployment type.
2. Multi-volume host without a consistency group: `preflight` must fail, not warn.
3. Server not SSM-managed: `preflight` must report the manual agent-install path, not crash.
4. `onboard` run twice: second run exits 0 and creates no extra host-record change or launch-template version when nothing changed.
5. `lab-down` run twice, or after a partial `lab-up`: exits 0 and lists leftovers instead of failing on missing resources.

---

## File structure

| Path (in NEW) | Responsibility |
|---|---|
| `modules/orchestrator/*.tf` | Reusable module: Lambda, SSM docs, EventBridge, SNS, IAM, isolated / drill-iSCSI / Lambda SGs |
| `modules/orchestrator/ssm/` | Automation template and invoker (from `OLD/ssm`) |
| `examples/lab/*.tf` | VPC, NAT, Multi-AZ FSxN, SVM, volumes, secret, Windows source, DRS replication template, `lab_setup` doc, RDP SG; calls the module |
| `examples/existing/*.tf` | Module call with existing identifiers as variables |
| `src/orchestrator/drs_fsxn/`, `src/orchestrator/tests/` | Lambda package and unit tests (from `OLD/lambda`) |
| `src/guest/FsxnDr.ps1`, `src/guest/tests/` | Guest library and Pester tests |
| `src/onboarding/preflight.py`, `src/onboarding/tests/` | Pure pre-flight evaluation logic |
| `status-page/` | As in `OLD/status-page` |
| `scripts/` | `common.sh`, `preflight.sh`, `onboard.sh`, `lab-up.sh`, `lab-down.sh`, `check-no-ids.sh`, existing lab scripts |
| `docs/` | architecture, safety-model, onboarding, lab-guide, status-page, cost, `validation/` |
| `.github/workflows/ci.yml` | CI |

---

### Task 1: Import, layout move and scrub gate

**Files:**
- Create: `scripts/check-no-ids.sh`, `scripts/tests/test_check_no_ids.sh`
- Create (copy): everything in File structure marked "from OLD", at the new paths
- Modify: `.gitignore` (append `.terraform/`, `*.tfstate*`, `terraform.tfvars`, `tfplan`, `.build/`, `__pycache__/`, `scripts/.launch-action-id-*` if not already present)

**Interfaces:**
- Produces: `scripts/check-no-ids.sh [path...]` — exit 0 when clean, exit 1 and print `file:line:match` for each hit. Patterns: 12-digit numbers, `i-[0-9a-f]{8,17}`, `vol-`, `fs-`, `s-[0-9a-f]{17}`, `arn:aws:...:\d{12}:`, e-mail addresses. Allowlist: exactly the synthetic placeholders in Global Constraints, `noreply@github.com`, and paths under `.git/`.

- [ ] **Step 1: Write the failing gate test** `scripts/tests/test_check_no_ids.sh`: creates temp files and asserts exit codes — a file containing a fake 12-digit account number -> 1; a non-repeating fake instance id -> 1; a non-example.com e-mail address -> 1; a file containing only `123456789012`, `i-0123456789abcdef0`, `me@example.com` -> 0.
- [ ] **Step 2: Run** `bash scripts/tests/test_check_no_ids.sh` — Expected: FAIL (script missing).
- [ ] **Step 3: Implement** `scripts/check-no-ids.sh` with `grep -rInE` over the given paths (default `.`), excluding `.git` and `.terraform`, filtering allowlisted matches.
- [ ] **Step 4: Run the test** — Expected: PASS.
- [ ] **Step 5: Copy files** per File structure using `cp -r` from `OLD` (exclusions in Global Constraints). Map: `lambda/src/drs_fsxn` -> `src/orchestrator/drs_fsxn`, `lambda/tests` -> `src/orchestrator/tests`, `guest` -> `src/guest`, `ssm` -> `modules/orchestrator/ssm`, `status-page`, `scripts`, `terraform` -> `examples/lab` (split in Task 3/4), `README.md`, `PLAN.md` -> `docs/architecture.md`, `GAPS.md`/`REVIEW.md`/`TEST-PLAN.md` -> `docs/validation/`.
- [ ] **Step 6: Scrub.** Run `scripts/check-no-ids.sh`; replace every hit with the placeholder or a generic phrase ("the lab account"). Hostnames such as `APP01` and the `drs-fsxn` prefix are not sensitive and stay. Re-run until exit 0. Also read the diff of README and TEST-PLAN by eye for anything the patterns miss (tags, creator names, account aliases).
- [ ] **Step 7: Commit** on branch `chore/<issue>-import-and-scrub`: `git add -A && git commit -m "chore: import solution from scratch-pad and scrub identifiers"`. PR, merge.

### Task 2: Source layout keeps tests green

**Files:**
- Modify: `src/orchestrator/tests/test_workflows.py:8-9` (sys.path: `..` instead of `../src`), `src/guest/tests/FsxnDr.Tests.ps1` (dot-source path), `status-page/tests/test_collector.py` (import path if changed)
- Create: `src/orchestrator/__init__.py` not needed — keep package `drs_fsxn`

**Interfaces:**
- Produces: commands that must pass from repo root:
  `python3 -m unittest discover -s src/orchestrator/tests` (49), `python3 -m unittest discover -s status-page/tests` (15), `pwsh -c "Invoke-Pester src/guest/tests"` (15).

- [ ] **Step 1: Run the three commands** — Expected: FAIL on path errors (this is the failing test).
- [ ] **Step 2: Fix the paths** in the three test files only; do not change production code.
- [ ] **Step 3: Run the three commands** — Expected: 49, 15 and 15 tests pass.
- [ ] **Step 4: Commit** `refactor: adapt test paths to new layout`; PR, merge.

### Task 3: Terraform module `modules/orchestrator`

**Files:**
- Create: `modules/orchestrator/{main,lambda,iam,ssm,events,security,variables,outputs,versions}.tf` by moving from `examples/lab/` (staging copy of OLD `terraform/`): `lambda.tf`, `ssm.tf`, `events.tf`, `iam.tf` (Lambda, automation, recovery roles, `drs_operator` policy), and the isolated, drill-iSCSI and Lambda SGs from `security.tf`.
- Modify: `modules/orchestrator/lambda.tf` archive `source_dir` to `${path.module}/../../src/orchestrator`, `excludes = ["tests", "drs_fsxn/__pycache__"]`; `ssm.tf` file refs to `${path.module}/../../src/guest/FsxnDr.ps1` and `${path.module}/ssm/...`.

**Interfaces:**
- Produces (module inputs, existing names kept): `name_prefix` (string), `vpc_id`, `lambda_subnet_ids` (list), `dr_subnet_id`, `fsxn_security_group_id`, `fsxn_management_ip`, `svm_name`, `ontap_secret_arn`, `recovery_security_group_ids` (list, the existing production app SG; replaces the lab `app` SG reference), `ontap_verify_tls` (bool, default `true`), `drill_ttl_hours`, `drill_qos_max_iops`, `drill_qos_max_mbps`, `alert_email` (default `""`, subscription only when set), `environment`, `tags`.
- Produces (outputs, existing names kept): `orchestrator_function`, `param_prefix`, `post_launch_document`, `isolated_security_group_id`, `recovery_instance_profile`, `attach_luns_document`, `drs_operator_policy_arn`, `sns_topic_arn`.
- The FSxN SG ingress rules for iSCSI (from isolated + drill-iSCSI SGs) and management (from Lambda SG) are created in the module against `fsxn_security_group_id`.

- [ ] **Step 1: Record the baseline.** In OLD's lab state or a plan on `examples/lab` before the move, save the IAM policy documents and SG rules (`terraform show -json | jq` of `aws_iam_role_policy`, `aws_vpc_security_group_*`) to the scratchpad directory for the diff in Task 4 Step 5.
- [ ] **Step 2: Write the failing check:** `terraform -chdir=modules/orchestrator init -backend=false && terraform -chdir=modules/orchestrator validate` — Expected: FAIL (undeclared references to lab resources).
- [ ] **Step 3: Replace each lab reference** with the input listed above (`aws_subnet.private[*].id` -> `var.lambda_subnet_ids`, `local.ontap_management_ip` -> `var.fsxn_management_ip`, `aws_secretsmanager_secret.ontap.arn` -> `var.ontap_secret_arn`, `aws_security_group.app.id` -> `var.recovery_security_group_ids`, and so on). Lambda env `ONTAP_VERIFY_TLS = tostring(var.ontap_verify_tls)`.
- [ ] **Step 4: Run** `terraform fmt -check -recursive modules && terraform -chdir=modules/orchestrator validate` — Expected: `Success! The configuration is valid.`
- [ ] **Step 5: Commit** `refactor: extract orchestrator Terraform module`; PR, merge.

### Task 4: `examples/lab` consumes the module

**Files:**
- Modify: `examples/lab/{network,fsxn,source,variables,outputs,versions}.tf`, `security.tf` (keep `fsxn` SG, `app` SG with RDP, no orchestrator SGs)
- Create: `examples/lab/main.tf` (module call), `examples/lab/terraform.tfvars.example`

**Interfaces:**
- Consumes: the Task 3 module inputs and outputs.
- Produces: lab outputs unchanged in name (`source_instance_id`, `source_hostname`, `iscsi_ips`, `region`, `lab_setup_document`, `dr_subnet_id`, plus the module outputs re-exported) so `scripts/common.sh` keeps working with `TF_DIR=examples/lab`.

- [ ] **Step 1: Failing check:** `terraform -chdir=examples/lab init -backend=false && terraform -chdir=examples/lab validate` — Expected: FAIL (module call missing).
- [ ] **Step 2: Add `module "orchestrator"`** (`source = "../../modules/orchestrator"`) wiring lab resources in; the lab passes `ontap_verify_tls = false` explicitly with a comment (self-signed FSxN certificate).
- [ ] **Step 3: Run** `terraform fmt -check -recursive . && terraform -chdir=examples/lab validate` — Expected: valid.
- [ ] **Step 4: `terraform plan`** in the lab account (fresh state is fine) — Expected: plan succeeds, 0 errors.
- [ ] **Step 5: Diff review.** Compare IAM policy and SG rule JSON from the plan against the Task 3 baseline. Every difference must be explained in the PR description (expected: names/refs only, plus TLS flag). Any widened permission blocks the merge.
- [ ] **Step 6: Commit** `refactor: lab example uses orchestrator module`; PR, merge.

### Task 5: `examples/existing`

**Files:**
- Create: `examples/existing/{main,variables,outputs,versions}.tf`, `examples/existing/terraform.tfvars.example`

**Interfaces:**
- Consumes: the module inputs from Task 3, all as variables (`vpc_id`, `lambda_subnet_ids`, `dr_subnet_id`, `fsxn_security_group_id`, `fsxn_management_ip`, `svm_name`, `ontap_secret_arn`, `recovery_security_group_ids`).
- Produces: the module outputs re-exported, so `scripts/common.sh` works with `TF_DIR=examples/existing`.

- [ ] **Step 1: Failing check:** `terraform -chdir=examples/existing validate` — Expected: FAIL (no config).
- [ ] **Step 2: Write the files**; `tfvars.example` uses only placeholders. Add a header comment listing prerequisites: DRS initialised, account-level replication template exists, FSxN route tables include the Lambda subnets' tables (old finding L-3).
- [ ] **Step 3: Run** `terraform fmt -check -recursive . && terraform -chdir=examples/existing init -backend=false && terraform -chdir=examples/existing validate` — Expected: valid.
- [ ] **Step 4: Commit** `feat: add existing-infrastructure example`; PR, merge.

### Task 6: `preflight`

**Files:**
- Create: `src/onboarding/preflight.py`, `src/onboarding/tests/test_preflight.py`, `scripts/preflight.sh`

**Interfaces:**
- Produces: `evaluate(facts: dict) -> list[Check]` where `Check = namedtuple("Check", "name status detail")` and `status in {"pass","fail","warn"}`. `facts` keys: `fsx_deployment_type` (str), `ssm_online` (bool), `mpio_claimed` (bool|None), `host_iqn` (str|None), `igroup_lun_count` (int), `volume_names` (list[str]), `consistency_group` (str|None), `lif_reachable` (list[bool]), `drs_agent_state` (str|None). `ok(checks) -> bool` is true when no `fail`.
- `scripts/preflight.sh <instance-id> --fsx-id <fs-...> [--cg <name>]` gathers facts with the AWS CLI and SSM Run Command (reuse `run_ps` from `common.sh`), calls `python3 -m onboarding.preflight` with the facts JSON on stdin, prints a table, exits non-zero on any `fail`.

- [ ] **Step 1: Write failing tests** in `test_preflight.py`, one each: `test_single_az_fails` (`fsx_deployment_type="SINGLE_AZ_2"` -> check `fsx_multi_az` is `fail`, detail contains `SINGLE_AZ_2`); `test_multi_az_passes` (`MULTI_AZ_1` and `MULTI_AZ_2`); `test_multi_volume_without_cg_fails` (two volume names, `consistency_group=None` -> `fail`); `test_single_volume_without_cg_passes`; `test_not_ssm_managed_warns_manual_install` (`ssm_online=False` -> `warn`, detail mentions manual agent install, and later checks reporting `None` facts yield `warn`, not an exception); `test_mpio_not_claimed_fails`; `test_one_lif_unreachable_fails` (`[True, False]`); `test_no_luns_for_iqn_fails`; `test_healthy_host_ok` (`ok(...)` is True).
- [ ] **Step 2: Run** `python3 -m unittest discover -s src/onboarding/tests` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `evaluate` and `ok` as above; pure, no I/O, no AWS imports.
- [ ] **Step 4: Run tests** — Expected: all pass.
- [ ] **Step 5: Implement `scripts/preflight.sh`** (fact gathering only; logic stays in Python). Manual check: run against the lab source after Task 9 and record the output in the PR.
- [ ] **Step 6: Commit** `feat: add preflight checks for existing servers`; PR, merge.

### Task 7: `onboard`

**Files:**
- Create: `scripts/onboard.sh`; Modify: `scripts/install-drs-agent.sh`, `scripts/configure-drs.sh`, `scripts/common.sh` (take `HOST`, `INSTANCE_ID`, `IQN`, `TARGETS`, `TF_DIR` from arguments or env instead of lab-only outputs; default `TF_DIR=examples/lab` only when set by `lab-up`)

**Interfaces:**
- Consumes: `preflight.sh` (Task 6), module outputs (Task 3), Lambda action `register_source` (event keys as in `src/orchestrator/drs_fsxn/handler.py`: `hostname`, `instanceId`, `iqn`, plus options).
- Produces: `scripts/onboard.sh --instance-id <i-…> --hostname <HOST> --iqn <iqn> [--cg <name>] [--drill]` runs in order: preflight (abort on fail) -> install agent boot-disk-only (skip when already replicating) -> `register_source` -> configure launch template and trigger -> optional first drill via `scripts/drs-test.sh drill`.

- [ ] **Step 1: Failing check:** `bash scripts/onboard.sh --help` exits 0 and prints usage; `bash scripts/onboard.sh` with no arguments exits 2. Run both — Expected: FAIL (script missing).
- [ ] **Step 2: Implement** argument parsing and the step order above; each step checks current state first so a rerun changes nothing (agent already `CONTINUOUS` -> skip; host record equal -> skip; launch template already carries the isolated SG and trigger -> skip, no new version).
- [ ] **Step 3: Run the Step 1 checks** — Expected: PASS.
- [ ] **Step 4: Commit** `feat: add onboard script`; PR, merge. End-to-end proof happens in Task 9.

### Task 8: `lab-up` and `lab-down`

**Files:**
- Create: `scripts/lab-up.sh`, `scripts/lab-down.sh`

**Interfaces:**
- Produces: `scripts/lab-up.sh` = `terraform apply` in `examples/lab`, `lab-bootstrap.sh`, then `onboard.sh` for the lab source. `scripts/lab-down.sh` performs, each tolerant of "not found": terminate DRS recovery instances; disconnect and delete the DRS source server; Lambda `lab_cleanup`; delete `/drs-fsxn/host/*` and `/drs-fsxn/disks/*` parameters; delete the DRS default replication/conversion security groups in the lab VPC; `terraform destroy`; finally list remaining EBS volumes and snapshots tagged `AWSElasticDisasterRecoveryManaged` and print them (never delete them silently).

- [ ] **Step 1: Failing check:** `bash scripts/lab-down.sh --dry-run` prints the planned steps and exits 0 without calling AWS; run it — Expected: FAIL (script missing).
- [ ] **Step 2: Implement** `--dry-run` and the step list above using `aws ... || true` patterns only where the spec says "tolerant", with a logged line for each skipped step.
- [ ] **Step 3: Run `--dry-run` twice** — Expected: exit 0 both times, identical output.
- [ ] **Step 4: Commit** `feat: add lab-up and lab-down`; PR, merge.

### Task 9: Lab re-validation

**Files:**
- Create: `docs/validation/revalidation-2026-11.md`

- [ ] **Step 1:** Run `scripts/lab-up.sh` (about 45 min for Multi-AZ FSxN plus sync).
- [ ] **Step 2: Drill:** `scripts/drs-test.sh drill`, then `verify`, `inspect`, `prod-check`. Pass = production untouched, drill instance rebooted once while isolated, `verify_sessions` gate logged, QoS cap applied; `terminate` removes the clones.
- [ ] **Step 3: Recovery:** `CONFIRM=yes scripts/drs-test.sh recovery`. Pass = old source fenced (IQN rotated), recovered instance sees the production LUNs.
- [ ] **Step 4: Teardown:** `scripts/lab-down.sh`, then run it a second time. Pass = both exit 0; leftovers list empty or explained.
- [ ] **Step 5:** Write the results (using placeholders, no IDs) into the validation doc; run `scripts/check-no-ids.sh`; commit `docs: record post-refactor validation`; PR, merge. If a step fails, fix on a new issue/branch and repeat once.

### Task 10: CI

**Files:**
- Create: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: jobs on push and PR, all on `ubuntu-latest`: `python` (Lambda, status-page and onboarding unit tests), `pester` (installs PowerShell Core and Pester 5, runs `src/guest/tests`), `terraform` (`fmt -check -recursive`, `init -backend=false` and `validate` for `modules/orchestrator`, `examples/lab`, `examples/existing`), `scrub` (`scripts/check-no-ids.sh` and `scripts/tests/test_check_no_ids.sh`).

- [ ] **Step 1: Write the workflow.** Pin action versions to full tags.
- [ ] **Step 2: Push the branch and open the PR** — Expected: all four jobs green. Fix and re-push until green.
- [ ] **Step 3: Commit** `ci: add test, terraform and scrub workflow`; merge. Set the four jobs as required checks on `main` if repository settings allow.

### Task 11: Docs, community files and follow-up issues

**Files:**
- Create/Modify: `README.md`, `docs/{architecture,safety-model,onboarding,lab-guide,status-page,cost}.md`, `CONTRIBUTING.md`, `SECURITY.md`

**Interfaces:**
- README sections: what problem this solves, architecture picture (from `docs/architecture.md`), three purposes with entry commands (`lab-up`, `preflight` + `onboard`, `status-page/server.py --demo`), unsupported list (single-AZ FSxN, cross-Region, VSS, WSFC, Linux, on-premises), the reboot-step warning, links to `docs/`.
- `docs/cost.md`: Multi-AZ FSxN, NAT gateway and instance hourly drivers with the lab's approximate monthly figure and a `lab-down` reminder; no account IDs.
- `docs/onboarding.md`: prerequisites (EC2, SSM-managed, MAZ FSxN, MPIO claiming iSCSI, DRS initialised), the four commands in order, rollback.

- [ ] **Step 1:** Write the files; every command shown in the docs must be one that exists in `scripts/`.
- [ ] **Step 2:** Run `scripts/check-no-ids.sh` — Expected: exit 0.
- [ ] **Step 3:** File one GitHub issue each, labelled `enhancement` and `security`, for: CHAP for production initiators, least-privilege ONTAP role, TLS verification with a CA-signed certificate, CloudWatch alarms and runbooks, VPC-endpoint option, S3 drill report, hosted status page.
- [ ] **Step 4: Commit** `docs: README, guides and community files`; PR, merge. Tag `v0.1.0` after CI is green on `main` and Task 9 passed.

---

## Self-review notes

- Spec coverage: layout and fresh history (T1, T2), module boundary and TLS default (T3), lab as consumer (T4, T9), existing example (T5), preflight and onboard (T6, T7), lab teardown (T8), status page moved as-is (T1) with demo entry in README (T11), CI and scrub gate (T1, T10), docs, cost, CONTRIBUTING, SECURITY (T11), hardening filed as issues (T11).
- Not covered on purpose: hosted status page, failback re-run, on-premises servers (spec non-goals / calls).
- Open for the builder: whether `preflight.sh` fact gathering is bash or a small Python wrapper; both satisfy the interface.
