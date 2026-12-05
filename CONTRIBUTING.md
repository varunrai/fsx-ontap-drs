# Contributing

Thanks for helping. This repository restructures a lab-validated design, so changes to safety behaviour are
reviewed strictly (see "Safety controls" below).

## Workflow

1. Open an issue first (bug or enhancement) and label it. Describe what and why.
2. Create a branch for that issue.
3. Commit, push the branch and open a pull request to `main` that references the issue.
4. CI must be green. After the merge, delete the branch and close the issue.

## Run the tests exactly as CI does

The scripts need bash >= 4.4 (macOS ships 3.2; `scripts/common.sh` stops with a clear message on older versions).

CI (`.github/workflows/ci.yml`) runs these on every pull request. Run them from the repository root.

```bash
# Python unit tests
python3 -m unittest discover -s src/orchestrator/tests
python3 -m unittest discover -s status-page/tests
python3 -m unittest discover -s src/onboarding/tests

# Shell: syntax check, then the hermetic tests (no AWS calls)
bash -n scripts/*.sh scripts/tests/*.sh
(set -e; for t in scripts/tests/test_*.sh; do echo "=== $t"; bash "$t"; done)

# Pester (PowerShell Core with Pester 5+)
pwsh -c "Invoke-Pester src/guest/tests -CI"

# Terraform: format, then init and validate the module and both examples
terraform fmt -check -recursive
for d in modules/orchestrator examples/lab examples/existing; do
  terraform -chdir=$d init -backend=false -input=false
  terraform -chdir=$d validate
done

# Scrub gate
bash scripts/tests/test_check_no_ids.sh
bash scripts/check-no-ids.sh
```

Python 3.12 and Ubuntu are what CI uses. Run `terraform fmt -recursive` before committing Terraform changes.

## Never commit identifiers

`scripts/check-no-ids.sh` fails if it finds real-looking AWS account ids, resource ids (`i-`, `vol-`, `fs-`,
`sg-`, `subnet-`, `vpc-` ...), ARNs with account ids or e-mail addresses. Use the synthetic placeholders
`123456789012`, `i-0123456789abcdef0` and `example.com`. This applies to code, tests, docs, issues, pull
requests and commit messages. Run `scripts/check-no-ids.sh` with no arguments before pushing: inside a git
repository it scans only tracked files, so git-ignored local files (tfvars, state) are never read or printed.
Pass explicit paths to scan anything else. Also never commit credentials, private keys, `terraform.tfvars` or Terraform
state (they are git-ignored; keep it that way).

## Safety controls

The isolated security group at launch, the reboot-while-isolated step, IQN rotation, the `verify_sessions`
gate, the ownership rules for ONTAP changes and fail-closed mode detection are the point of this project
([docs/safety-model.md](docs/safety-model.md)). Do not weaken, bypass or reorder them without a test that
proves the drill still cannot reach production LUNs and a recovery still fences the old source. A pull
request that touches them should say which control changed and which test covers it.

## Style

- Keep changes focused; do not reformat unrelated files.
- Orchestrator: put new code in the module for its concern (`drill.py`, `recovery.py`, `launch.py`, `onboarding.py`;
  see [the code layout](docs/architecture.md#orchestrator-code-layout)), not back in `workflows.py`. Adapters import
  boto3 lazily or duck-type its errors, because the unit tests run without it.
- Terraform: keep the existing style, avoid renaming variables or outputs unless required (the scripts read
  output names).
- Scripts must be idempotent where the existing ones are, and every command shown in docs must exist in
  `scripts/`.
