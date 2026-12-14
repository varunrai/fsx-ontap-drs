# Contributing

Thanks for helping. This repository restructures a lab-validated design, so changes to safety behaviour are
reviewed strictly (see "Safety controls" below).

## Workflow

1. Open an issue first (bug or enhancement) and label it. Describe what and why.
2. Create a branch for that issue.
3. Commit, push the branch and open a pull request to `main` that references the issue.
4. CI must be green. After the merge, delete the branch and close the issue.

## Run the tests

The scripts need bash >= 4.4 (macOS ships 3.2; `scripts/common.sh` stops with a clear message on older versions),
`jq` and LF line endings. The CI jobs for the hermetic shell tests (`shell` and `shell-macos`) are temporarily disabled, so run
those tests
locally when you change `scripts/`. When enabled, CI runs them on Ubuntu and on macOS (Homebrew bash, the scripts on
macOS's own tools). The tests run the scripts with `PATH=$T/bin:$TEST_PATH` (default `/usr/bin:/bin`); set
`TEST_PATH` when bash 5, `jq` or `python3` live elsewhere. `.gitattributes` checks every text file out with LF on any OS, also with
`core.autocrlf=true` ([#322](https://github.com/varunrai/fsx-ontap-drs/issues/322)), so a Windows clone can be run from
WSL. A clone made before that change keeps its CRLF files until they are checked out again:
`git rm --cached -r . -q && git reset --hard`. Git Bash is not supported
([onboarding](docs/onboarding.md#operator-machine)).

CI (`.github/workflows/ci.yml`) runs the equivalent of these on every pull request. Run them from the repository root.

```bash
# Python unit tests
python3 -m unittest discover -s src/orchestrator/tests
python3 -m unittest discover -s status-page/tests
python3 -m unittest discover -s src/onboarding/tests

# Shell: syntax check of every script, then the hermetic tests (no AWS calls)
for f in scripts/*.sh scripts/tests/*.sh; do bash -n "$f" || echo "syntax error: $f"; done
(set -e; for t in scripts/tests/test_*.sh; do echo "=== $t"; bash "$t"; done)

# Pester (Pester 5+)
pwsh -c "Invoke-Pester src/guest/tests -CI"

# Terraform: format, then init and validate both modules and both examples; terraform test where there are tests
terraform fmt -check -recursive
for d in modules/orchestrator modules/backup examples/lab examples/existing; do
  terraform -chdir=$d init -backend=false -input=false
  terraform -chdir=$d validate
  if [ -d "$d/tests" ]; then terraform -chdir=$d test; fi   # mock providers, no AWS credentials
done

# Scrub gate
bash scripts/tests/test_check_no_ids.sh
bash scripts/check-no-ids.sh
```

Python 3.12 and Ubuntu are what CI uses. Run `terraform fmt -recursive` before committing Terraform changes.

- The guest library runs under Windows PowerShell 5.1 on the servers. `pwsh` (PowerShell 7) behaves differently in
  places (a lone object has no `.Count` in 5.1), so run Pester under `powershell.exe` too when you change
  `src/guest/`.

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
- Orchestrator: put new code in the module for its concern (`drill.py`, `recovery.py`, `launch.py`, `onboarding.py`,
  `restore_points.py`; see [the code layout](docs/architecture.md#orchestrator-code-layout)), not back in
  `workflows.py`. Adapters import
  boto3 lazily or duck-type its errors, because the unit tests run without it.
- Terraform: keep the existing style, avoid renaming variables or outputs unless required (the scripts read
  output names).
- Scripts must be idempotent where the existing ones are, and every command shown in docs must exist in
  `scripts/`.

## Documentation

Each fact has one home; other pages link to it rather than repeat it.

| Page | Owns |
|---|---|
| [README.md](README.md) | What the project is, scope, status, where to start |
| [docs/architecture.md](docs/architecture.md) | How a drill, a recovery and the restore points work; the host record; several file systems; the code layout |
| [docs/safety-model.md](docs/safety-model.md) | The control layers, mode detection and every fail-closed rule |
| [docs/workflow.md](docs/workflow.md) | What Terraform deploys, what each script does in which order, and the reference tables (scripts, Lambda actions, module inputs) |
| [docs/onboarding.md](docs/onboarding.md), [docs/lab-guide.md](docs/lab-guide.md) | The operator procedures, for an existing server and for the lab |
| [docs/status-page.md](docs/status-page.md), [status-page/README.md](status-page/README.md) | The status page for operators, and its data sources and schema |
| [docs/validation/evidence.md](docs/validation/evidence.md) | What was tested in the lab and what it found; IDs such as `L-17` are stable and code refers to them |

When a change alters behaviour, update the page that owns it in the same pull request. Do not renumber or reuse an
evidence ID; add new ones at the end of their section. Write identifiers as placeholders (see above).
