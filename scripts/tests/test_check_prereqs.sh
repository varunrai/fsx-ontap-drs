#!/usr/bin/env bash
# check-prereqs.sh: the operator-machine checks, the simulated AWS permissions, the DRS checks, the install offers
# and the re-check loop, against a fake aws, fake installers and a PATH that holds only what the test puts there.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SCRIPT="$ROOT/scripts/check-prereqs.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
FIND_PATH="${TEST_PATH:-/usr/bin:/bin}:$PATH"
real() { PATH="$FIND_PATH" command -v "$1"; }
BASH_BIN="$(real bash)"; JQ="$(real jq)"
fail=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fail=1; }
BIN="$T/bin"

# mkbin: a fresh PATH directory with the core utilities, the real jq and python3, and the fakes
mkbin() {
  local u p
  rm -rf "$BIN"; mkdir -p "$BIN"
  for u in awk sed grep tr head cut wc mktemp rm date sort cat mkdir dirname uname id jq python3 env bash ln chmod; do
    p="$(real "$u")" && ln -s "$p" "$BIN/$u"
  done
  cat >"$BIN/aws" <<FAKE
#!$BASH_BIN
echo "\$*" >>"\$FAKE_LOG"
while [[ "\${1:-}" == --cli-* ]]; do shift 2; done
[[ "\${1:-}" == --version ]] && { echo "aws-cli/\${FAKE_AWS_VER:-2.15.0} Python/3.11 Linux/x86_64"; exit 0; }
svc="\${1:-}" op="\${2:-}"; shift 2 2>/dev/null
case "\$svc \$op" in
  "configure get") [[ -n "\${FAKE_REGION:-}" ]] && { echo "\$FAKE_REGION"; exit 0; }; exit 1 ;;
  "sts get-caller-identity")
    [[ "\${FAKE_STS:-}" == expired ]] && { echo "An error occurred (ExpiredToken) when calling the GetCallerIdentity operation: token expired" >&2; exit 254; }
    echo "{\"Account\":\"123456789012\",\"Arn\":\"\${FAKE_ARN:-arn:aws:sts::123456789012:assumed-role/Admin/me}\"}" ;;
  "iam get-role") echo "arn:aws:iam::123456789012:role/aws-reserved/sso.amazonaws.com/Admin" ;;
  "iam simulate-principal-policy")
    args=("\$@"); acts=(); i=0; arn=""
    while ((i < \${#args[@]})); do
      case "\${args[i]}" in
        --policy-source-arn) arn="\${args[i+1]}"; i=\$((i+2)) ;;
        --action-names) i=\$((i+1)); while ((i < \${#args[@]})) && [[ "\${args[i]}" != --* ]]; do acts+=("\${args[i]}"); i=\$((i+1)); done ;;
        *) i=\$((i+2)) ;;
      esac
    done
    echo "SIM \$arn \${#acts[@]}" >>"\$FAKE_LOG"
    [[ "\${FAKE_SIM:-}" == denied ]] && { echo "An error occurred (AccessDenied) when calling the SimulatePrincipalPolicy operation: not authorized to perform: iam:SimulatePrincipalPolicy" >&2; exit 254; }
    for a in "\${acts[@]}"; do for b in \${FAKE_BADACTION:-}; do
      [[ "\$a" == "\$b" ]] && { echo "An error occurred (InvalidInput) when calling the SimulatePrincipalPolicy operation: invalid action \$a" >&2; exit 254; }
    done; done
    out=""; for a in "\${acts[@]}"; do for d in \${FAKE_DENY:-}; do [[ "\$a" == "\$d" ]] && out+="\$a"\$'\t'; done; done
    printf '%s\n' "\${out%\$'\t'}" ;;
  "drs describe-replication-configuration-templates")
    case "\${FAKE_DRS:-ok}" in
      uninit) echo "An error occurred (UninitializedAccountException) when calling the operation: not initialized" >&2; exit 254 ;;
      denied) echo "An error occurred (AccessDeniedException) when calling the operation: not authorized" >&2; exit 254 ;;
    esac
    jq -cn --argjson n "\${FAKE_TEMPLATES:-1}" '{items: [range(\$n) | {}]}' ;;
  "iam get-instance-profile")
    [[ -n "\${FAKE_NO_PROFILE:-}" ]] && { echo "An error occurred (NoSuchEntity) when calling the GetInstanceProfile operation" >&2; exit 254; }
    echo 1 ;;
  "service-quotas get-service-quota") echo "\${FAKE_VPC_QUOTA:-5}.0" ;;
  "ec2 describe-vpcs") echo "\${FAKE_VPCS:-1}" ;;
  "ec2 describe-instances") printf '%s\t%s\n' running "\${FAKE_PLATFORM:-windows}" ;;
  "ssm describe-instance-information") echo "\${FAKE_SSM:-Online}" ;;
  "fsx describe-file-systems") printf '%s\t%s\n' "\${FAKE_FSX:-MULTI_AZ_1}" AVAILABLE ;;
  "secretsmanager describe-secret") echo ontap-creds ;;
  *) echo "fake aws: unexpected call \$svc \$op" >&2; exit 99 ;;
esac
FAKE
  printf '#!%s\n[[ "${1:-}" == version ]] && echo "Terraform v${FAKE_TF:-1.9.8}"\n' "$BASH_BIN" >"$BIN/terraform"
  printf '#!%s\necho fake-uuid\n' "$BASH_BIN" >"$BIN/uuidgen"
  chmod +x "$BIN/aws" "$BIN/terraform" "$BIN/uuidgen"
}
# installers: apt-get "installs" jq and uuid-runtime by creating the command; sudo just runs the command
add_installers() {
  cat >"$BIN/apt-get" <<FAKE
#!$BASH_BIN
echo "apt-get \$*" >>"\$FAKE_LOG"
[[ "\${1:-}" == install ]] || exit 0
for a in "\$@"; do case "\$a" in
  jq) ln -sf "\$REAL_JQ" "\$BIN_DIR/jq" ;;
  uuid-runtime) printf '#!$BASH_BIN\necho fake-uuid\n' >"\$BIN_DIR/uuidgen"; chmod +x "\$BIN_DIR/uuidgen" ;;
esac; done
FAKE
  printf '#!%s\nexec "$@"\n' "$BASH_BIN" >"$BIN/sudo"
  chmod +x "$BIN/apt-get" "$BIN/sudo"
}

# run <VAR=value ...> -- <script args...>: stdin from $T/stdin when ANSWERS is set, else /dev/null
run() {
  local envs=()
  while [[ $# -gt 0 && "$1" != -- ]]; do envs+=("$1"); shift; done
  shift
  : >"$T/aws.log"
  local in=/dev/null; [[ -n "${ANSWERS+x}" ]] && { printf '%b' "$ANSWERS" >"$T/stdin"; in="$T/stdin"; }
  OUT="$(env -i PATH="$BIN" HOME="$T" NO_COLOR=1 AWS_REGION=us-east-1 FAKE_LOG="$T/aws.log" BIN_DIR="$BIN" REAL_JQ="$JQ" \
    ${envs[@]+"${envs[@]}"} "$BASH_BIN" "$SCRIPT" "$@" <"$in" 2>&1)"; RC=$?
}
has() { grep -Eq -- "$1" <<<"$OUT"; }
check() { # check <label> <rc> <regex that must match> [<regex that must not match>]
  local label="$1" rc="$2" want="$3" not="${4:-}"
  if [[ $RC -eq $rc ]] && has "$want" && { [[ -z "$not" ]] || ! has "$not"; }; then ok "$label"
  else bad "$label (rc=$RC, wanted $rc)"; sed 's/^/    | /' <<<"$OUT" | head -25; fi
}
BASE=(--mode existing --no-install --once)

mkbin
run -- "${BASE[@]}"
check "everything present and allowed: exit 0 with nothing missing" 0 '0 missing' 'FAIL'
has 'PASS  Orchestrator Lambda and SSM Run Command' && ok "each permission group is reported" || bad "permission groups are reported"
has 'PASS  DRS is initialised' && has 'replication configuration template exists' && ok "DRS state is reported" || bad "DRS state is reported"

# --- operator machine ---------------------------------------------------------------------------------------
mkbin; rm "$BIN/jq"
run -- "${BASE[@]}"
check "jq missing: FAIL, the AWS checks are skipped, exit 1" 1 'FAIL  jq not found' 'AWS access'
has 'skipped: the AWS checks need the AWS CLI and jq' && ok "the skipped AWS checks are explained" || bad "skipped AWS checks are explained"

mkbin; rm "$BIN/aws"
run -- --mode existing --once
check "aws missing without a terminal: says how to get the install offer, installs nothing" 1 'FAIL  AWS CLI v2 not found' 'Install what is missing'
has 'Run this script in a terminal' && ok "no terminal: the offer is explained" || bad "no terminal: the offer is explained"

mkbin; FAKE_AWS_VER=1.27.0 run FAKE_AWS_VER=1.27.0 -- "${BASE[@]}"
check "AWS CLI v1: FAIL" 1 'FAIL  AWS CLI 1.27.0 is not v2'

mkbin; run FAKE_TF=1.5.7 -- --mode lab --no-install --once
check "Terraform 1.5.7: too old for the lab (needs 1.9)" 1 'FAIL  Terraform 1.5.7 is older than 1.9.0'
run FAKE_TF=1.5.7 -- "${BASE[@]}"
check "Terraform 1.5.7: enough for an existing server" 0 'PASS  Terraform 1.5.7' 'older than'

mkbin; rm -f "$BIN/uname"    # a symlink to the real one: remove it first, never write through it
printf '#!%s\necho MINGW64_NT-10.0\n' "$BASH_BIN" >"$BIN/uname"; chmod +x "$BIN/uname"
run -- "${BASE[@]}"
check "Git Bash (MINGW): FAIL pointing to WSL" 1 'FAIL  Git Bash/MSYS/Cygwin is not supported'
has 'wsl --install' && ok "Git Bash: WSL is named" || bad "Git Bash: WSL is named"

mkbin
run -- --mode existing --machine-only --no-install --once
check "--machine-only: no AWS call" 0 'Operator machine' 'AWS access'
[[ ! -s "$T/aws.log" ]] || ! grep -q 'sts ' "$T/aws.log" && ok "--machine-only: nothing sent to AWS" || bad "--machine-only: nothing sent to AWS"

# --- AWS credentials and permissions ------------------------------------------------------------------------
mkbin
run FAKE_STS=expired -- "${BASE[@]}"
check "expired credentials: FAIL with the sign-in hint, no permission check" 1 'FAIL  no working AWS credentials' 'AWS permissions'
has 'aws sso login' && ok "expired credentials: sign-in commands named" || bad "expired credentials: sign-in commands named"

run "FAKE_DENY=lambda:InvokeFunction ssm:SendCommand ec2:StopInstances" -- "${BASE[@]}"
check "denied required actions: FAIL names them" 1 'FAIL  Orchestrator Lambda and SSM Run Command: missing lambda:InvokeFunction ssm:SendCommand'
has 'WARN  EC2: stop and start the source .*\(optional\): missing ec2:StopInstances' && ok "a denied optional action is a WARN" || bad "a denied optional action is a WARN"
has '--print-policy' && ok "the way to get the policy is named" || bad "the way to get the policy is named"

run FAKE_SIM=denied -- "${BASE[@]}"
check "simulation not allowed: WARN, not FAIL, with the list of actions" 0 'WARN  cannot verify permissions' 'FAIL'
has 'iam:SimulatePrincipalPolicy' && has -- '--list-actions' && ok "cannot simulate: how to see the required actions" || bad "cannot simulate: how to see the required actions"

run FAKE_ARN=arn:aws:iam::123456789012:root -- "${BASE[@]}"
check "root user: every action is allowed" 0 'PASS  signed in as the account root user'

run -- "${BASE[@]}"
grep -q '^SIM arn:aws:iam::123456789012:role/aws-reserved/sso.amazonaws.com/Admin ' "$T/aws.log" \
  && ok "assumed role: the real role ARN (with its path) is simulated" || { bad "assumed role: role ARN simulated"; cat "$T/aws.log" | head; }

run FAKE_ARN=arn:aws:iam::123456789012:user/alice -- "${BASE[@]}"
grep -q '^SIM arn:aws:iam::123456789012:user/alice ' "$T/aws.log" && ok "IAM user: its ARN is simulated" || bad "IAM user: its ARN is simulated"

run FAKE_BADACTION=lambda:GetFunction "FAKE_DENY=lambda:InvokeFunction" -- "${BASE[@]}"
check "an action IAM rejects: the rest of the group is still judged, the bad name is reported" 1 \
  'FAIL  Orchestrator Lambda and SSM Run Command: missing lambda:InvokeFunction$'
has 'did not recognise these action names.* lambda:GetFunction' && ok "unknown action name reported" || bad "unknown action name reported"

# --- modes: what each one asks for ---------------------------------------------------------------------------
run -- --mode operator --no-install --once
has 'Terraform: Lambda' && bad "operator mode must not ask for deploy rights" || ok "operator mode asks only for operator rights"
run -- --mode lab --no-install --once
has 'Lab: FSx for ONTAP file system' && has 'Terraform: Lambda' && ok "lab mode asks for lab and deploy rights" || bad "lab mode asks for lab and deploy rights"

# --- DRS -----------------------------------------------------------------------------------------------------
run FAKE_DRS=uninit -- "${BASE[@]}"
check "DRS not initialised: FAIL with the command" 1 'FAIL  DRS is not initialised in us-east-1'
has 'aws drs initialize-service --region us-east-1' && ok "initialise command named" || bad "initialise command named"

run FAKE_TEMPLATES=0 -- "${BASE[@]}"
check "no replication template, existing server: FAIL" 1 'FAIL  no DRS replication configuration template'
run FAKE_TEMPLATES=0 -- --mode lab --no-install --once
has 'WARN  no DRS replication configuration template yet' && has 'manage_drs_replication_template = true' \
  && ok "no template in the lab: WARN naming the Terraform switch" || bad "no template in the lab: WARN naming the Terraform switch"

run FAKE_NO_PROFILE=1 -- "${BASE[@]}"
check "DRS service role profile missing: FAIL" 1 'FAIL  instance profile AWSElasticDisasterRecoveryReplicationServerRole does not exist'

run FAKE_VPCS=5 FAKE_VPC_QUOTA=5 -- --mode lab --no-install --once
check "lab: VPC quota full is a FAIL" 1 'FAIL  VPC quota is full: 5 of 5'

# --- Terraform inputs and your own server --------------------------------------------------------------------
mkdir -p "$T/tfd"; printf 'creator_tag = "your-username"\n' >"$T/tfd/terraform.tfvars"
run -- --mode lab --no-install --once --tf-dir "$T/tfd"
check "lab: the placeholder creator_tag is a FAIL" 1 'FAIL  terraform.tfvars does not set creator_tag'
printf 'creator_tag = "someone"\n' >"$T/tfd/terraform.tfvars"
run -- --mode lab --no-install --once --tf-dir "$T/tfd"
has 'PASS  terraform.tfvars sets creator_tag' && ok "lab: a real creator_tag passes" || bad "lab: a real creator_tag passes"
run -- --mode lab --no-install --once --tf-dir "$T/tfd"
check "no region in terraform.tfvars: FAIL, there is no default Region" 1 'FAIL  no Region for Terraform: region is required and has no default'
run TF_VAR_region=eu-west-1 -- --mode lab --no-install --once --tf-dir "$T/tfd"
has 'PASS  region comes from TF_VAR_region \(eu-west-1\)' && ok "TF_VAR_region counts as a Region" || bad "TF_VAR_region counts as a Region"
printf 'region = "eu-west-1" # chosen\ncreator_tag = "someone"\n' >"$T/tfd/terraform.tfvars"
run -- --mode lab --no-install --once --tf-dir "$T/tfd" --region eu-west-1
has 'PASS  terraform.tfvars sets region \(eu-west-1\)' && ok "terraform.tfvars region is reported" || bad "terraform.tfvars region is reported"
rm "$T/tfd/terraform.tfvars"
run -- "${BASE[@]}" --tf-dir "$T/tfd"
has 'WARN  .*terraform.tfvars does not exist yet' && ok "missing terraform.tfvars is a WARN with the copy command" || bad "missing terraform.tfvars is a WARN"

run -- "${BASE[@]}" --instance-id i-0123456789abcdef0 --fsx-id fs-0123456789abcdef0 \
  --ontap-secret-arn arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-creds-AbCdEf
check "your server, file system and secret: all found" 0 'is Multi-AZ' 'FAIL'
has 'is online in SSM' && has 'ONTAP credentials secret exists' && ok "server online and secret found" || bad "server online and secret found"
run FAKE_FSX=SINGLE_AZ_1 -- "${BASE[@]}" --fsx-id fs-0123456789abcdef0
check "single-AZ file system: FAIL" 1 'FAIL  fs-0123456789abcdef0 is not Multi-AZ'
run FAKE_PLATFORM=None -- "${BASE[@]}" --instance-id i-0123456789abcdef0
check "non-Windows instance: FAIL" 1 'FAIL  i-0123456789abcdef0 is not a Windows instance'

# --- installing what is missing, and checking again ---------------------------------------------------------
mkbin; add_installers; rm "$BIN/jq"
run -- --mode existing --once --yes
check "--yes: jq is installed, the machine is re-checked, the AWS checks then run" 0 '0 missing'
has 'Re-checking the operator machine after the installs' && ok "--yes: re-checked after the install" || bad "--yes: re-checked after the install"
has 'PASS  jq' && has 'AWS access' && has 'apt-get install -y jq' && ok "--yes: install command shown, jq found afterwards" || bad "--yes: jq found afterwards"
grep -q '^apt-get install -y jq' "$T/aws.log" && ok "--yes: apt-get ran with jq" || bad "--yes: apt-get ran with jq"

mkbin; add_installers; rm "$BIN/uuidgen"
ANSWERS='n\n' run PREREQS_ASSUME_TTY=1 -- --mode existing --once
check "answer n: nothing installed, the item stays FAIL" 1 'skipped uuidgen' 'Re-checking'
grep -q '^apt-get install' "$T/aws.log" && bad "answer n: must not install" || ok "answer n: nothing installed"

mkbin; add_installers; rm "$BIN/uuidgen"
ANSWERS='n\n\ny\n' run PREREQS_ASSUME_TTY=1 -- --mode existing
n="$(grep -c 'Prerequisite check:' <<<"$OUT")"
if [[ $RC -eq 0 && "$n" -eq 2 ]] && has 'press Enter to check again' && has 'Re-checking the operator machine'; then
  ok "re-check loop: n, Enter, then y installs and the second evaluation passes"
else bad "re-check loop (rc=$RC, passes=$n)"; sed 's/^/    | /' <<<"$OUT" | tail -30; fi

mkbin; add_installers; rm "$BIN/uuidgen"
ANSWERS='n\nq\n' run PREREQS_ASSUME_TTY=1 -- --mode existing
check "q at the re-check prompt: stops with exit 1" 1 'press Enter to check again'

mkbin; rm "$BIN/uuidgen"      # no package manager on this PATH
run -- --mode existing --once --yes
check "--yes without a package manager: says to install by hand, still reports" 1 'no supported package manager' 'Re-checking'

mkbin; add_installers; rm "$BIN/terraform"; rm "$BIN/sudo"
run -- --mode existing --once --yes
has 'needs root and sudo is not installed' && ok "no root and no sudo: the install is refused with a reason" || bad "no sudo: refused with a reason"

# --- line endings: every script, not only common.sh -----------------------------------------------------------
mkbin
mkdir -p "$T/repo/scripts"; cp "$SCRIPT" "$T/repo/scripts/check-prereqs.sh"
printf '#!/usr/bin/env bash\n:\n' >"$T/repo/scripts/common.sh"
printf '#!/usr/bin/env bash\r\n:\r\n' >"$T/repo/scripts/configure-drs.sh"
OUT="$(env -i PATH="$BIN" HOME="$T" NO_COLOR=1 FAKE_LOG="$T/aws.log" "$BASH_BIN" "$T/repo/scripts/check-prereqs.sh" \
  --mode existing --machine-only --no-install --once 2>&1)"; RC=$?
check "a CRLF script other than common.sh: FAIL naming it" 1 'FAIL  scripts with CRLF line endings.*: configure-drs.sh'

# --- the Region checked is the Region Terraform deploys to ----------------------------------------------------
printf 'region = "ap-south-1"\ncreator_tag = "someone"\n' >"$T/tfd/terraform.tfvars"
run -- --mode lab --no-install --once --tf-dir "$T/tfd"
check "terraform.tfvars Region differs from the Region checked: WARN naming both" 0 \
  'WARN  terraform.tfvars deploys to ap-south-1 but this run checked us-east-1'
has 'check again with --region ap-south-1' && ok "mismatch: how to check the right Region" || bad "mismatch: how to check the right Region"
run -- --mode lab --no-install --once --tf-dir "$T/tfd" --region ap-south-1
check "same Region: no mismatch warning" 0 'PASS  terraform.tfvars sets region \(ap-south-1\)' 'this run checked'
rm "$T/tfd/terraform.tfvars"

# --- macOS's bash 3.2 (when this machine has it): the script must still start and report the old bash ----------
if [[ -x /bin/bash ]] && (( $(/bin/bash -c 'echo "${BASH_VERSINFO[0]}"') < 4 )); then
  mkbin
  OUT="$(env -i PATH="$BIN" HOME="$T" NO_COLOR=1 FAKE_LOG="$T/aws.log" /bin/bash "$SCRIPT" \
    --mode existing --machine-only --no-install --once 2>&1)"; RC=$?
  check "bash 3.2: starts and reports the old bash" 1 'FAIL  bash 3\.2.* is too old' 'syntax error'
  OUT="$(env -i PATH="$BIN" HOME="$T" /bin/bash "$SCRIPT" --mode lab --list-actions 2>&1)"; RC=$?
  check "bash 3.2: the action list prints" 0 'lambda:InvokeFunction' 'syntax error'
else
  ok "bash 3.2 not on this machine: covered by the macOS workflow"
fi

# --- actions and policy --------------------------------------------------------------------------------------
mkbin
run -- --mode lab --list-actions
over="$(printf '%s\n' "$OUT" | cut -f3 | sort | uniq -c | awk '$1 > 50')"
[[ $RC -eq 0 && -z "$over" ]] && ok "no permission group has more than 50 actions (one simulation call each)" || bad "groups over 50 actions: $over"
bad_names="$(printf '%s\n' "$OUT" | cut -f4 | grep -Ev '^[a-z0-9-]+:[A-Za-z0-9*]+$' || true)"
[[ -z "$bad_names" ]] && ok "every action name has the form service:Action" || bad "malformed action names: $bad_names"
run -- --mode operator --list-actions; n_op="$(wc -l <<<"$OUT")"
run -- --mode existing --list-actions; n_ex="$(wc -l <<<"$OUT")"
run -- --mode lab --list-actions; n_lab="$(wc -l <<<"$OUT")"
(( n_op < n_ex && n_ex < n_lab )) && ok "each mode is a superset of the one before ($n_op < $n_ex < $n_lab)" || bad "mode sizes $n_op $n_ex $n_lab"

OUT="$(env -i PATH="$BIN" "$BASH_BIN" "$SCRIPT" --mode lab --print-policy 2>/dev/null)"; RC=$?
docs=0 okdocs=0
while IFS= read -r line; do
  docs=$((docs + 1))
  (( ${#line} <= 6144 )) && jq -e '.Version == "2012-10-17" and (.Statement | length) > 0 and all(.Statement[]; .Effect == "Allow")' <<<"$line" >/dev/null && okdocs=$((okdocs + 1))
done <<<"$OUT"
[[ $RC -eq 0 && $docs -ge 1 && $docs -eq $okdocs ]] && ok "--print-policy: $docs valid policy document(s), each under 6144 characters" || bad "--print-policy ($docs docs, $okdocs valid)"
grep -q 'lambda:InvokeFunction' <<<"$OUT" && grep -q 'fsx:CreateFileSystem' <<<"$OUT" && ok "--print-policy lab includes operator and lab actions" || bad "--print-policy contents"

# --- arguments -----------------------------------------------------------------------------------------------
refused() { # refused <label> <text> args...
  local label="$1" want="$2"; shift 2
  run -- "$@"
  if [[ $RC -eq 2 ]] && has "$want" && [[ ! -s "$T/aws.log" ]]; then ok "$label"; else bad "$label (rc=$RC)"; sed 's/^/    | /' <<<"$OUT" | head -4; fi
}
for opt in --mode --region --tf-dir --instance-id --fsx-id --ontap-secret-arn; do
  refused "$opt as the last argument: refused" "$opt needs a value" "$opt"
done
refused "bad --mode: refused" "--mode must be" --mode nonsense
refused "bad --instance-id: refused" "invalid --instance-id" --instance-id nope
refused "bad --fsx-id: refused" "invalid --fsx-id" --fsx-id nope
refused "bad --ontap-secret-arn: refused" "invalid --ontap-secret-arn" --ontap-secret-arn nope
refused "--yes with --no-install: refused" "contradict" --yes --no-install
refused "unknown argument: refused" "unknown argument" --bogus
run -- --help; [[ $RC -eq 0 ]] && has 'Usage:' && ok "--help prints the usage" || bad "--help prints the usage"

exit $fail
