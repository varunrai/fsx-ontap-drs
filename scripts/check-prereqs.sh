#!/usr/bin/env bash
# Prerequisite check for the operator machine and the AWS account: what exists, what is missing, and (for the
# operator machine) an offer to install what is missing. Safe to run as often as you like: it only reads, except
# for the installs you agree to, and it re-evaluates everything on every run.
#
# This script is deliberately standalone and written for bash 3.2 (the macOS default): it must start on a machine
# whose bash is too old for the other scripts, so that it can tell you so. Do not source common.sh here.
# Output lines: PASS (exists), WARN (recommended or could not be checked), FAIL (required and missing).
# Exit: 0 nothing required is missing, 1 something required is missing, 2 usage error.

usage() {
  cat <<USAGE
Usage: $0 [--mode lab|existing|operator] [options]

What to check (default: ask when interactive, else existing):
  --mode lab        build the lab in a fresh account (examples/lab): deploy rights for the lab, drills, teardown
  --mode existing   protect your own server (examples/existing): deploy rights for the module, onboarding, drills
  --mode operator   only run drills, recovery and onboarding against an orchestrator somebody else deployed

Options:
  --region <r>              AWS Region to check (default: AWS_REGION, AWS_DEFAULT_REGION, the profile's region)
  --tf-dir <dir>            Terraform example directory (default: examples/lab or examples/existing)
  --instance-id <i-...>     existing mode: also check that this server exists and is online in SSM
  --fsx-id <fs-...>         existing mode: also check that this FSx for ONTAP file system is Multi-AZ
  --ontap-secret-arn <arn>  existing mode: also check that this ONTAP credentials secret exists
  --machine-only            check only the operator machine (no AWS calls)
  --yes                     install missing operator-machine tools without asking (needs root or sudo)
  --no-install              never offer to install; only report
  --once                    check once and exit, do not offer to re-check
  --list-actions            print the AWS actions for the mode as TSV (level, severity, group, action) and exit
  --print-policy            print the AWS actions for the mode as IAM policy documents (JSON) and exit
  -h, --help

Without --yes or --no-install the script asks before each install, then re-checks. When something is still
missing it waits so you can fix it and press Enter to re-check; rerun it at any time to evaluate again.
Checks for the AWS account use your current AWS credentials (AWS_PROFILE and friends) and change nothing.
USAGE
}

ORIG_ARGS=("$@")
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }

MODE="" REGION_ARG="" TF_DIR_ARG="" INSTANCE_ID="" FSX_ID="" SECRET_ARN=""
MACHINE_ONLY=false ASSUME_YES=false NO_INSTALL=false ONCE=false LIST_ACTIONS=false PRINT_POLICY=false
while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --mode|--region|--tf-dir|--instance-id|--fsx-id|--ontap-secret-arn)
      # the value must exist: a `shift 2` with one argument left would fail and loop forever (#216)
      [ $# -ge 2 ] && [ -n "$2" ] || bad "$1 needs a value" ;;
  esac
  case "$1" in
    --mode) case "$2" in lab|existing|operator) MODE="$2" ;; *) bad "--mode must be lab, existing or operator" ;; esac; shift 2 ;;
    --region) REGION_ARG="$2"; shift 2 ;;
    --tf-dir) TF_DIR_ARG="$2"; shift 2 ;;
    --instance-id) [[ "$2" =~ ^i-[0-9a-f]{8,17}$ ]] || bad "invalid --instance-id '$2'"; INSTANCE_ID="$2"; shift 2 ;;
    --fsx-id) [[ "$2" =~ ^fs-[0-9a-f]{8,17}$ ]] || bad "invalid --fsx-id '$2'"; FSX_ID="$2"; shift 2 ;;
    --ontap-secret-arn) [[ "$2" =~ ^arn:[a-z-]+:secretsmanager:[a-z0-9-]+:[0-9]{12}:secret:.+ ]] \
                          || bad "invalid --ontap-secret-arn"; SECRET_ARN="$2"; shift 2 ;;
    --machine-only) MACHINE_ONLY=true; shift ;;
    --yes) ASSUME_YES=true; shift ;;
    --no-install) NO_INSTALL=true; shift ;;
    --once) ONCE=true; shift ;;
    --list-actions) LIST_ACTIONS=true; shift ;;
    --print-policy) PRINT_POLICY=true; shift ;;
    *) bad "unknown argument '$1'" ;;
  esac
done
$ASSUME_YES && $NO_INSTALL && bad "--yes and --no-install contradict each other"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------------------------------------------------------
# Terminal handling
# ---------------------------------------------------------------------------------------------------------------
INTERACTIVE=false
{ [ -t 0 ] && [ -t 1 ]; } && INTERACTIVE=true
[ "${PREREQS_ASSUME_TTY:-}" = 1 ] && INTERACTIVE=true     # tests and wrappers that feed answers on stdin
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
  C_G=$'\033[32m' C_Y=$'\033[33m' C_R=$'\033[31m' C_B=$'\033[1m' C_Z=$'\033[0m'
else
  C_G="" C_Y="" C_R="" C_B="" C_Z=""
fi

# ---------------------------------------------------------------------------------------------------------------
# The AWS permissions: level|severity|group|actions. Level 1 = running drills, recovery and onboarding (every mode),
# 2 = also deploying modules/orchestrator with Terraform (existing, lab), 3 = also building and tearing down the lab.
# Severity R = required (FAIL when denied), O = optional (WARN). Keep each group at 50 actions or fewer.
# The lists come from the AWS calls in scripts/ and from the resource types in modules/ and examples/; a provider
# upgrade can add calls, so a clean check is a strong signal, not a guarantee: terraform plan is the final test.
# ---------------------------------------------------------------------------------------------------------------
actions_table() {
  cat <<'TABLE'
1|R|Orchestrator Lambda and SSM Run Command|lambda:InvokeFunction lambda:GetFunction ssm:SendCommand ssm:GetCommandInvocation ssm:DescribeInstanceInformation ssm:GetParameter ssm:GetParameters ssm:GetParametersByPath ssm:PutParameter ssm:ListAssociations ssm:StartAssociationsOnce ssm:DescribeAutomationExecutions ssm:GetAutomationExecution
1|R|DRS: onboarding, drills and recovery|drs:DescribeSourceServers drs:GetReplicationConfiguration drs:UpdateReplicationConfiguration drs:GetLaunchConfiguration drs:UpdateLaunchConfiguration drs:ListLaunchActions drs:PutLaunchAction drs:StartRecovery drs:DescribeJobs drs:DescribeJobLogItems drs:DescribeRecoveryInstances drs:TerminateRecoveryInstances drs:DisconnectRecoveryInstance drs:DeleteRecoveryInstance drs:DescribeReplicationConfigurationTemplates
1|R|EC2: tags, reboot and launch templates|ec2:DescribeInstances ec2:DescribeTags ec2:CreateTags ec2:RebootInstances ec2:DescribeLaunchTemplateVersions ec2:CreateLaunchTemplateVersion ec2:ModifyLaunchTemplate ec2:DescribeSecurityGroups ec2:DescribeVolumes
1|R|FSx: read file systems and volumes, tag volumes|fsx:DescribeFileSystems fsx:DescribeVolumes fsx:DescribeStorageVirtualMachines fsx:TagResource
1|R|IAM: DRS service roles|iam:GetInstanceProfile
1|O|IAM: pass the recovery role (the module's operator policy grants it)|iam:PassRole
1|O|DRS: initialise the service, failback|drs:InitializeService drs:ReverseReplication
1|O|EC2: stop and start the source (fencing, restore-lun.sh)|ec2:StopInstances ec2:StartInstances
1|O|AWS Backup: restore test|backup:ListRecoveryPointsByBackupVault backup:GetRecoveryPointRestoreMetadata backup:StartRestoreJob backup:DescribeRestoreJob fsx:DeleteVolume
2|R|Terraform: Lambda|lambda:CreateFunction lambda:DeleteFunction lambda:GetFunction lambda:GetFunctionConfiguration lambda:GetFunctionCodeSigningConfig lambda:UpdateFunctionCode lambda:UpdateFunctionConfiguration lambda:AddPermission lambda:RemovePermission lambda:GetPolicy lambda:ListVersionsByFunction lambda:ListTags lambda:TagResource lambda:UntagResource
2|R|Terraform: IAM roles and policies|iam:CreateRole iam:DeleteRole iam:GetRole iam:UpdateAssumeRolePolicy iam:UpdateRole iam:PutRolePolicy iam:GetRolePolicy iam:DeleteRolePolicy iam:AttachRolePolicy iam:DetachRolePolicy iam:ListRolePolicies iam:ListAttachedRolePolicies iam:ListInstanceProfilesForRole iam:TagRole iam:UntagRole iam:ListRoleTags iam:CreatePolicy iam:DeletePolicy iam:GetPolicy iam:GetPolicyVersion iam:ListPolicyVersions iam:CreatePolicyVersion iam:DeletePolicyVersion iam:TagPolicy iam:CreateInstanceProfile iam:DeleteInstanceProfile iam:GetInstanceProfile iam:AddRoleToInstanceProfile iam:RemoveRoleFromInstanceProfile iam:TagInstanceProfile iam:PassRole
2|R|Terraform: SSM documents, parameters and associations|ssm:CreateDocument ssm:DeleteDocument ssm:DescribeDocument ssm:GetDocument ssm:UpdateDocument ssm:UpdateDocumentDefaultVersion ssm:DescribeDocumentPermission ssm:ModifyDocumentPermission ssm:ListTagsForResource ssm:AddTagsToResource ssm:RemoveTagsFromResource ssm:CreateAssociation ssm:DeleteAssociation ssm:DescribeAssociation ssm:UpdateAssociation ssm:PutParameter ssm:GetParameter ssm:DeleteParameter ssm:DescribeParameters
2|R|Terraform: EventBridge, CloudWatch and SNS|events:PutRule events:DeleteRule events:DescribeRule events:PutTargets events:RemoveTargets events:ListTargetsByRule events:EnableRule events:DisableRule events:ListTagsForResource events:TagResource logs:CreateLogGroup logs:DeleteLogGroup logs:DescribeLogGroups logs:PutRetentionPolicy logs:ListTagsForResource logs:TagResource cloudwatch:PutMetricAlarm cloudwatch:DeleteAlarms cloudwatch:DescribeAlarms cloudwatch:ListTagsForResource cloudwatch:TagResource sns:CreateTopic sns:DeleteTopic sns:GetTopicAttributes sns:SetTopicAttributes sns:Subscribe sns:Unsubscribe sns:GetSubscriptionAttributes sns:ListTagsForResource sns:TagResource
2|R|Terraform: security groups and network reads|ec2:CreateSecurityGroup ec2:DeleteSecurityGroup ec2:DescribeSecurityGroups ec2:DescribeSecurityGroupRules ec2:AuthorizeSecurityGroupIngress ec2:AuthorizeSecurityGroupEgress ec2:RevokeSecurityGroupIngress ec2:RevokeSecurityGroupEgress ec2:ModifySecurityGroupRules ec2:CreateTags ec2:DeleteTags ec2:DescribeTags ec2:DescribeVpcs ec2:DescribeVpcAttribute ec2:DescribeSubnets ec2:DescribeAvailabilityZones ec2:DescribeNetworkInterfaces ec2:DescribeRouteTables
2|O|Terraform: AWS Backup copy (enable_backup)|backup:CreateBackupVault backup:DeleteBackupVault backup:DescribeBackupVault backup:CreateLogicallyAirGappedBackupVault backup:CreateBackupPlan backup:DeleteBackupPlan backup:GetBackupPlan backup:UpdateBackupPlan backup:CreateBackupSelection backup:DeleteBackupSelection backup:GetBackupSelection backup:ListTags backup:TagResource
2|O|Terraform: hosted status page (enable_status_page)|lambda:CreateFunctionUrlConfig lambda:GetFunctionUrlConfig lambda:UpdateFunctionUrlConfig lambda:DeleteFunctionUrlConfig
3|R|Lab: VPC, subnets, gateways and routes|ec2:CreateVpc ec2:DeleteVpc ec2:ModifyVpcAttribute ec2:CreateSubnet ec2:DeleteSubnet ec2:ModifySubnetAttribute ec2:CreateInternetGateway ec2:DeleteInternetGateway ec2:AttachInternetGateway ec2:DetachInternetGateway ec2:DescribeInternetGateways ec2:CreateRouteTable ec2:DeleteRouteTable ec2:CreateRoute ec2:DeleteRoute ec2:AssociateRouteTable ec2:DisassociateRouteTable ec2:AllocateAddress ec2:ReleaseAddress ec2:DescribeAddresses ec2:DescribeAddressesAttribute ec2:CreateNatGateway ec2:DeleteNatGateway ec2:DescribeNatGateways ec2:DescribeAccountAttributes
3|R|Lab: the Windows source instance|ec2:RunInstances ec2:TerminateInstances ec2:DescribeInstanceAttribute ec2:ModifyInstanceAttribute ec2:DescribeInstanceTypes ec2:DescribeInstanceCreditSpecifications ec2:DescribeImages ec2:DescribeSnapshots ec2:DescribeVolumes
3|R|Lab: FSx for ONTAP file system, SVM and volumes|fsx:CreateFileSystem fsx:DeleteFileSystem fsx:UpdateFileSystem fsx:CreateStorageVirtualMachine fsx:DeleteStorageVirtualMachine fsx:UpdateStorageVirtualMachine fsx:CreateVolume fsx:DeleteVolume fsx:UpdateVolume fsx:DescribeFileSystems fsx:DescribeStorageVirtualMachines fsx:DescribeVolumes fsx:TagResource fsx:UntagResource fsx:ListTagsForResource iam:CreateServiceLinkedRole
3|R|Lab: Secrets Manager (generated ONTAP admin secret)|secretsmanager:CreateSecret secretsmanager:DeleteSecret secretsmanager:DescribeSecret secretsmanager:GetSecretValue secretsmanager:PutSecretValue secretsmanager:UpdateSecret secretsmanager:GetResourcePolicy secretsmanager:TagResource
3|R|Lab: AMI lookup and the DRS replication template|ssm:GetParameters drs:CreateReplicationConfigurationTemplate drs:UpdateReplicationConfigurationTemplate drs:DeleteReplicationConfigurationTemplate drs:DescribeReplicationConfigurationTemplates drs:ListTagsForResource
3|R|Lab teardown: lab-down.sh|ec2:DeleteSnapshot ec2:DeleteVolume ec2:DescribeSnapshots drs:DisconnectSourceServer drs:DeleteSourceServer drs:DescribeRecoverySnapshots ssm:DeleteParameters fsx:DeleteVolume
3|O|Lab teardown: AWS Backup jobs and vaults|backup:ListBackupJobs backup:DeleteBackupVault
3|O|Lab: quota check|servicequotas:GetServiceQuota
TABLE
}

mode_level() { case "$1" in operator) echo 1 ;; existing) echo 2 ;; lab) echo 3 ;; esac; }

# actions_for_level <level>: the table rows up to that level
actions_for_level() { actions_table | awk -F'|' -v l="$1" '$1 <= l'; }

if $LIST_ACTIONS || $PRINT_POLICY; then
  [ -n "$MODE" ] || MODE=existing
  LVL="$(mode_level "$MODE")"
  if $LIST_ACTIONS; then
    actions_for_level "$LVL" | while IFS='|' read -r l s g a; do
      for x in $a; do printf '%s\t%s\t%s\t%s\n' "$l" "$s" "$g" "$x"; done
    done
    exit 0
  fi
  have jq || { echo "$(basename "$0"): --print-policy needs jq" >&2; exit 1; }
  echo "# Mode '$MODE'. One JSON policy document per line below the comment; each is under the 6144-character limit of a" >&2
  echo "# managed policy. Resource is \"*\": scope it down before you use it outside a test account." >&2
  actions_for_level "$LVL" | while IFS='|' read -r l s g a; do
    jq -cn --arg g "$g" --arg a "$a" '{sid: ($g | gsub("[^A-Za-z0-9]"; "")), actions: ($a | split(" "))}'
  done | jq -sc --argjson max 5800 '
    def stmt: {Sid: .sid, Effect: "Allow", Action: .actions, Resource: "*"};
    def doc($s): {Version: "2012-10-17", Statement: $s};
    reduce .[] as $s ([doc([])];
      (.[-1].Statement + [$s | stmt]) as $try
      | if ((doc($try) | tojson | length) > $max and (.[-1].Statement | length) > 0)
        then . + [doc([$s | stmt])]
        else .[-1] = doc($try) end)
    | .[]'
  exit 0
fi

# ---------------------------------------------------------------------------------------------------------------
# Report helpers
# ---------------------------------------------------------------------------------------------------------------
PASS_N=0 WARN_N=0 FAIL_N=0 MISSING="" ADVISE=""
reset_counts() { PASS_N=0 WARN_N=0 FAIL_N=0 MISSING="" ADVISE=""; }
pass() { PASS_N=$((PASS_N + 1)); printf '  %sPASS%s  %s\n' "$C_G" "$C_Z" "$*"; }
warn() { WARN_N=$((WARN_N + 1)); ADVISE="${ADVISE}${*}"$'\n'; printf '  %sWARN%s  %s\n' "$C_Y" "$C_Z" "$*"; }
fail() { FAIL_N=$((FAIL_N + 1)); MISSING="${MISSING}${*}"$'\n'; printf '  %sFAIL%s  %s\n' "$C_R" "$C_Z" "$*"; }
hint() { printf '          -> %s\n' "$*"; }
section() { printf '\n%s%s%s\n' "$C_B" "$*" "$C_Z"; }

# ver_of: the first dotted number in stdin (aws-cli/2.15.3 -> 2.15.3, Terraform v1.9.8 -> 1.9.8, jq-1.7.1 -> 1.7.1)
ver_of() { sed -n 's/[^0-9]*\([0-9][0-9]*\(\.[0-9][0-9]*\)*\).*/\1/p' | head -n 1; }
# ver_ge <a> <b>: a >= b for dotted numbers
ver_ge() {
  local IFS=. a b i x y
  a=($1) b=($2)
  for i in 0 1 2; do
    x="${a[$i]:-0}" y="${b[$i]:-0}"
    x="${x//[!0-9]/}" y="${y//[!0-9]/}"
    (( 10#${x:-0} > 10#${y:-0} )) && return 0
    (( 10#${x:-0} < 10#${y:-0} )) && return 1
  done
  return 0
}

# ---------------------------------------------------------------------------------------------------------------
# Installing on the operator machine
# ---------------------------------------------------------------------------------------------------------------
OS="$(uname -s 2>/dev/null)"
PM=""
if have brew; then PM=brew
elif have apt-get; then PM=apt
elif have dnf; then PM=dnf
elif have yum; then PM=yum
fi
SUDO=""
if [ "$(id -u 2>/dev/null)" != 0 ]; then if have sudo; then SUDO=sudo; else SUDO=NONE; fi; fi
case "$OS" in MINGW*|MSYS*|CYGWIN*) PM="" ;; esac

NEED_INSTALL="" TRIED="" INSTALLED_ANY=false
need() { case " $NEED_INSTALL " in *" $1 "*) ;; *) NEED_INSTALL="$NEED_INSTALL $1" ;; esac; }

pkg_for() { # pkg_for <key>: the package of the detected package manager ('' when it has none)
  case "$1:$PM" in
    jq:*) echo jq ;;
    python3:brew) echo python ;;
    python3:*) echo python3 ;;
    uuidgen:apt) echo uuid-runtime ;;
    uuidgen:dnf|uuidgen:yum) echo util-linux ;;
    bash:*) echo bash ;;
    curl:*) echo curl ;;
    unzip:*) echo unzip ;;
    aws:brew) echo awscli ;;
    terraform:brew) echo hashicorp/tap/terraform ;;
  esac
}
pm_line() { # pm_line <package...>: the command that installs them
  case "$PM" in
    brew) echo "brew install $*" ;;
    apt) echo "${SUDO:+$SUDO }apt-get update && ${SUDO:+$SUDO }apt-get install -y $*" ;;
    dnf) echo "${SUDO:+$SUDO }dnf install -y $*" ;;
    yum) echo "${SUDO:+$SUDO }yum install -y $*" ;;
  esac
}
pm_install() {
  case "$PM" in
    brew) brew install "$@" ;;
    apt) $SUDO apt-get update && $SUDO apt-get install -y "$@" ;;
    dnf) $SUDO dnf install -y "$@" ;;
    yum) $SUDO yum install -y "$@" ;;
    *) return 1 ;;
  esac
}
ensure_tool_pkg() { # ensure_tool_pkg <cmd> <key>: install a helper command through the package manager when missing
  have "$1" && return 0
  local p; p="$(pkg_for "$2")"
  [ -n "$p" ] || { echo "cannot install $1: no package known for $PM" >&2; return 1; }
  pm_install "$p"
}
linux_arch() { case "$(uname -m)" in x86_64|amd64) echo "$1" ;; aarch64|arm64) echo "$2" ;; *) return 1 ;; esac; }

TERRAFORM_FALLBACK=1.9.8
terraform_version_to_install() {
  local v="${TERRAFORM_VERSION:-}"
  [ -n "$v" ] || v="$(curl -fsSL --max-time 20 https://checkpoint-api.hashicorp.com/v1/check/terraform 2>/dev/null \
    | jq -r '.current_version // empty' 2>/dev/null || true)"
  [[ "$v" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || v="$TERRAFORM_FALLBACK"
  echo "$v"
}

# install_desc <key>: what the install will do (shown before asking); returns 1 when this machine has no way to do it
install_desc() {
  local k="$1" p
  [ -n "$PM" ] || { echo "no supported package manager (brew, apt-get, dnf, yum) found: install $k yourself"; return 1; }
  if [ "$SUDO" = NONE ] && [ "$PM" != brew ]; then echo "needs root and sudo is not installed: install $k yourself"; return 1; fi
  case "$k:$OS:$PM" in
    aws:Linux:brew|terraform:Linux:brew) p="$(pkg_for "$k")"; echo "    $(pm_line "$p")" ;;
    aws:Linux:*)
      echo "    download https://awscli.amazonaws.com/awscli-exe-linux-$(linux_arch x86_64 aarch64 2>/dev/null || echo ARCH).zip (HTTPS, from AWS)"
      echo "    unzip it in a temporary directory and run its installer: ${SUDO:+$SUDO }./aws/install --update"
      echo "    (curl and unzip are installed first when missing)" ;;
    terraform:Linux:*)
      echo "    download terraform_<version>_linux_<arch>.zip and its SHA256SUMS from https://releases.hashicorp.com"
      echo "    check the SHA-256 of the zip, then ${SUDO:+$SUDO }install it as /usr/local/bin/terraform"
      echo "    (version: \$TERRAFORM_VERSION, else the latest HashiCorp reports, else $TERRAFORM_FALLBACK; curl and unzip are installed first when missing)" ;;
    *)
      p="$(pkg_for "$k")"
      [ -n "$p" ] || { echo "no $PM package known for $k: install it yourself"; return 1; }
      echo "    $(pm_line "$p")" ;;
  esac
}

install_aws_linux() {
  local d a; a="$(linux_arch x86_64 aarch64)" || { echo "unsupported CPU $(uname -m)" >&2; return 1; }
  ensure_tool_pkg curl curl && ensure_tool_pkg unzip unzip || return 1
  d="$(mktemp -d)" || return 1
  if curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-$a.zip" -o "$d/awscliv2.zip" \
     && unzip -q "$d/awscliv2.zip" -d "$d/x" && $SUDO "$d/x/aws/install" --update; then rm -rf "$d"; return 0; fi
  rm -rf "$d"; return 1
}
install_terraform_linux() {
  local d a v zip want got
  a="$(linux_arch amd64 arm64)" || { echo "unsupported CPU $(uname -m)" >&2; return 1; }
  ensure_tool_pkg curl curl && ensure_tool_pkg unzip unzip || return 1
  v="$(terraform_version_to_install)"; zip="terraform_${v}_linux_${a}.zip"
  d="$(mktemp -d)" || return 1
  if ! curl -fsSL "https://releases.hashicorp.com/terraform/$v/$zip" -o "$d/$zip" \
     || ! curl -fsSL "https://releases.hashicorp.com/terraform/$v/terraform_${v}_SHA256SUMS" -o "$d/SHA256SUMS"; then
    echo "download failed" >&2; rm -rf "$d"; return 1
  fi
  want="$(awk -v f="$zip" '$2 == f { print $1 }' "$d/SHA256SUMS")"
  got="$( { sha256sum "$d/$zip" 2>/dev/null || shasum -a 256 "$d/$zip"; } | awk '{ print $1 }')"
  if [ -z "$want" ] || [ "$want" != "$got" ]; then echo "SHA-256 of $zip does not match the published sum" >&2; rm -rf "$d"; return 1; fi
  if unzip -q -o "$d/$zip" terraform -d "$d/x" && $SUDO install -m 0755 "$d/x/terraform" /usr/local/bin/terraform; then
    rm -rf "$d"; return 0
  fi
  rm -rf "$d"; return 1
}
install_run() { # install_run <key>
  local k="$1" p
  case "$k:$OS:$PM" in
    aws:Linux:brew|terraform:Linux:brew) ;;
    aws:Linux:*) install_aws_linux; return ;;
    terraform:Linux:*) install_terraform_linux; return ;;
  esac
  p="$(pkg_for "$k")"; [ -n "$p" ] && pm_install "$p"
}

# ask <question>: yes with --yes or after "y"; "a" answers yes to this and every later question of this pass.
ASSUME_ALL=false
ask() {
  local a
  if $ASSUME_YES; then printf '%s [y/N/a] y (--yes)\n' "$1"; return 0; fi
  if $ASSUME_ALL; then printf '%s [y/N/a] a (all)\n' "$1"; return 0; fi
  $INTERACTIVE || return 1
  printf '%s [y/N/a] ' "$1"
  read -r a || return 1
  case "$a" in y|Y|yes|YES) return 0 ;; a|A|all) ASSUME_ALL=true; return 0 ;; esac
  return 1
}

offer_installs() {
  local k desc
  [ -n "$NEED_INSTALL" ] || return 0
  $NO_INSTALL && return 0
  if ! $INTERACTIVE && ! $ASSUME_YES; then
    printf '\nMissing on this machine:%s\nRun this script in a terminal to be offered the installs, or add --yes.\n' "$NEED_INSTALL"
    return 0
  fi
  section "Install what is missing on this machine"
  for k in $NEED_INSTALL; do
    case " $TRIED " in *" $k "*) continue ;; esac
    TRIED="$TRIED $k"
    printf '\n  %s%s%s is missing. This would run:\n' "$C_B" "$k" "$C_Z"
    if ! desc="$(install_desc "$k")"; then printf '    %s\n' "$desc"; continue; fi
    printf '%s\n' "$desc"
    if ask "  Install $k now?"; then
      if install_run "$k"; then INSTALLED_ANY=true; hash -r 2>/dev/null; else printf '  %s: the install failed (see above); install it by hand and re-check\n' "$k"; fi
    else
      printf '  skipped %s\n' "$k"
    fi
  done
}

# ---------------------------------------------------------------------------------------------------------------
# Operator machine
# ---------------------------------------------------------------------------------------------------------------
TF_MIN=1.5.0
set_tf_min() { if [ "$MODE" = lab ]; then TF_MIN=1.9.0; else TF_MIN=1.5.0; fi; }
machine_checks() {
  section "Operator machine"
  NEED_INSTALL=""
  local v
  case "$OS" in
    MINGW*|MSYS*|CYGWIN*) fail "Git Bash/MSYS/Cygwin is not supported (no uuidgen, and it rewrites /drs-fsxn/... arguments)"
      hint "install WSL (wsl --install) and run the scripts from the Linux shell" ;;
    Linux|Darwin) pass "platform $OS ($(uname -m))" ;;
    *) warn "platform $OS is untested" ;;
  esac

  if (( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) )); then
    pass "bash $BASH_VERSION (needs >= 4.4)"
  else
    fail "bash $BASH_VERSION is too old (needs >= 4.4; macOS ships 3.2)"; need bash
    [ "$OS" = Darwin ] && hint "brew install bash, then run the scripts with that bash (it must come first in PATH)"
  fi

  if have aws; then
    v="$(aws --version 2>&1 | ver_of)"
    if [ -n "$v" ] && ver_ge "$v" 2.0.0; then pass "AWS CLI $v (needs v2)"
    else fail "AWS CLI ${v:-unknown version} is not v2"; need aws; hint "v1 has a different command set; install v2 and make sure it comes first in PATH"; fi
  else fail "AWS CLI v2 not found"; need aws; fi

  if have jq; then pass "jq $(jq --version 2>&1 | ver_of)"; else fail "jq not found"; need jq; fi

  if have python3; then
    v="$(python3 --version 2>&1 | ver_of)"
    if [ -n "$v" ] && ver_ge "$v" 3.0.0; then
      if ver_ge "$v" 3.12.0; then pass "python3 $v"; else pass "python3 $v (CI and the Lambda use 3.12; older versions are untested)"; fi
    else fail "python3 reports ${v:-no version}"; need python3; fi
  else fail "python3 not found"; need python3; fi

  if have uuidgen; then pass "uuidgen"; else fail "uuidgen not found (configure-drs.sh needs it)"; need uuidgen; fi

  if have terraform; then
    v="$(terraform version 2>&1 | head -n 1 | ver_of)"
    if [ -n "$v" ] && ver_ge "$v" "$TF_MIN"; then pass "Terraform $v (needs >= $TF_MIN for ${MODE:-existing})"
    else fail "Terraform ${v:-unknown version} is older than $TF_MIN"; need terraform; fi
  else fail "Terraform not found (needs >= $TF_MIN)"; need terraform; fi

  # The scripts must have LF line endings, or bash stops on the first carriage return.
  # Every script: a checkout can hold CRLF copies of some files only.
  local f crlf=""
  for f in "$ROOT"/scripts/*.sh; do
    [ -f "$f" ] || continue
    if LC_ALL=C grep -q $'\r' "$f"; then crlf="$crlf ${f##*/}"; fi
  done
  if [ -n "$crlf" ]; then
    fail "scripts with CRLF line endings (a Windows checkout):$crlf"
    hint "check them out again with LF, keeping your changes: commit or stash, then git rm --cached -r . -q && git reset --hard (CONTRIBUTING.md), or clone inside WSL"
  else pass "scripts have LF line endings"; fi
}

# ---------------------------------------------------------------------------------------------------------------
# AWS account
# ---------------------------------------------------------------------------------------------------------------
awsq() { aws --cli-connect-timeout 10 --cli-read-timeout 60 "$@"; }
is_denied() { case "$1" in *AccessDenied*|*"not authorized"*|*UnauthorizedOperation*|*"is not authorized"*) return 0 ;; esac; return 1; }

SIM_ERR="" SIM_UNKNOWN="" SIM_DENIED=""
SIM_QUERY='EvaluationResults[?EvalDecision!=`allowed`].EvalActionName'
# sim_one <principal arn> <action...>: simulate; the actions that are not allowed go to SIM_DENIED (space separated),
# the error text to SIM_ERR. Not run in a subshell: the callers read the globals.
sim_one() {
  local arn="$1" out err rc=0; shift
  err="$(mktemp)"
  out="$(awsq iam simulate-principal-policy --policy-source-arn "$arn" --resource-arns '*' --action-names "$@" \
      --query "$SIM_QUERY" --output text 2>"$err")" || rc=$?
  SIM_ERR="$(head -c 300 "$err" | tr '\r\n' '  ')"; rm -f "$err"
  [ $rc -eq 0 ] || return 1
  SIM_DENIED="$(printf '%s\n' "$out" | tr '\t' '\n' | grep -v -e '^$' -e '^None$' | tr '\n' ' ' || true)"
  return 0
}
# sim_group <principal arn> <action...>: SIM_DENIED = the actions the principal's policies do not allow.
# Returns 2 when the simulation itself is not allowed. An action name IAM does not know is added to SIM_UNKNOWN.
sim_group() {
  local arn="$1" a; shift
  SIM_DENIED=""
  sim_one "$arn" "$@" && return 0
  is_denied "$SIM_ERR" && return 2
  # one action name the simulator rejects fails the whole call: ask again one action at a time
  local acc=""
  for a in "$@"; do
    if sim_one "$arn" "$a"; then acc="$acc$SIM_DENIED"
    elif is_denied "$SIM_ERR"; then return 2
    else SIM_UNKNOWN="$SIM_UNKNOWN $a"; fi
  done
  SIM_DENIED="$acc"
  return 0
}

# principal_arn <caller arn>: the IAM user or role ARN to simulate; ROOT when the caller is the account root
principal_arn() {
  local arn="$1" acct part rest role p
  part="$(printf '%s' "$arn" | cut -d: -f2)"; acct="$(printf '%s' "$arn" | cut -d: -f5)"
  case "$arn" in
    *:root) echo ROOT ;;
    *:user/*) echo "$arn" ;;
    *:assumed-role/*)
      rest="${arn#*:assumed-role/}"; role="${rest%%/*}"
      # an SSO or path role has a path the STS ARN leaves out: ask IAM for the real one
      p="$(awsq iam get-role --role-name "$role" --query Role.Arn --output text 2>/dev/null || true)"
      case "$p" in arn:*) echo "$p" ;; *) echo "arn:$part:iam::$acct:role/$role" ;; esac ;;
    *) echo "" ;;
  esac
}

permission_checks() {
  local lvl arn caller l s g a denied rc n
  SIM_UNKNOWN=""
  lvl="$(mode_level "$MODE")"; caller="$CALLER_ARN"
  section "AWS permissions for mode '$MODE' (simulated from your IAM policies)"
  arn="$(principal_arn "$caller")"
  if [ "$arn" = ROOT ]; then pass "signed in as the account root user: every action is allowed (use an IAM role for real work)"; return 0; fi
  if [ -z "$arn" ]; then
    warn "cannot simulate permissions for $caller (federated or unknown principal type)"
    hint "see the required actions with: $0 --mode $MODE --list-actions"; return 0
  fi
  PERM_FAIL_BASE=$FAIL_N
  while IFS='|' read -r l s g a; do
    # shellcheck disable=SC2086
    sim_group "$arn" $a && rc=0 || rc=$?
    denied="$SIM_DENIED"
    if [ $rc -eq 2 ]; then
      warn "cannot verify permissions: iam:SimulatePrincipalPolicy is not allowed for you ($(printf '%s' "$SIM_ERR" | head -c 120))"
      hint "ask an administrator to run this script, or to grant iam:SimulatePrincipalPolicy and iam:GetRole to your identity"
      hint "the full list of required actions: $0 --mode $MODE --list-actions   (as IAM policy JSON: --print-policy)"
      return 0
    fi
    n="$(printf '%s' "$a" | wc -w | tr -d ' ')"
    denied="${denied% }"
    if [ -z "${denied// /}" ]; then pass "$g ($n action$([ "$n" = 1 ] || echo s))"
    elif [ "$s" = R ]; then fail "$g: missing ${denied}"
    else warn "$g (optional): missing ${denied}"; fi
  done < <(actions_for_level "$lvl")
  if [ -n "$SIM_UNKNOWN" ]; then
    warn "IAM did not recognise these action names (the list needs an update):$SIM_UNKNOWN"
  fi
  if [ "$FAIL_N" -gt "$PERM_FAIL_BASE" ]; then
    hint "give the identity the actions above; to see them all as IAM policy JSON: $0 --mode $MODE --print-policy"
  fi
  hint "the simulation checks identity policies and permission boundaries, not SCPs or resource policies"
}

drs_checks() {
  local out err ids p n
  section "AWS Elastic Disaster Recovery in $REGION"
  err="$(mktemp)"
  if out="$(awsq drs describe-replication-configuration-templates --output json 2>"$err")"; then
    n="$(jq '.items | length' <<<"$out" 2>/dev/null || echo 0)"
    pass "DRS is initialised in $REGION"
    if [ "${n:-0}" -gt 0 ]; then pass "an account-level replication configuration template exists ($n)"
    elif [ "$MODE" = lab ]; then
      warn "no DRS replication configuration template yet"
      hint "set manage_drs_replication_template = true in examples/lab/terraform.tfvars (staging subnet in the DR AZ), or create one"
    else
      fail "no DRS replication configuration template (the staging subnet must be in the DR AZ)"
      hint "create one in the DRS console (Settings > Default replication settings); examples/existing does not create it"
    fi
  else
    p="$(cat "$err")"
    case "$p" in
      *UninitializedAccount*|*"not initialized"*|*"not been initialized"*)
        fail "DRS is not initialised in $REGION"; hint "aws drs initialize-service --region $REGION" ;;
      *) if is_denied "$p"; then warn "cannot read DRS templates (drs:DescribeReplicationConfigurationTemplates is not allowed)"
         else warn "could not read DRS in $REGION: $(printf '%s' "$p" | head -c 160 | tr '\r\n' '  ')"; fi ;;
    esac
  fi
  rm -f "$err"
  # the DRS service roles must sit inside their instance profiles, or replication stalls (lab finding L-10)
  for p in AWSElasticDisasterRecoveryReplicationServerRole AWSElasticDisasterRecoveryConversionServerRole; do
    err="$(mktemp)"
    if ids="$(awsq iam get-instance-profile --instance-profile-name "$p" --query 'length(InstanceProfile.Roles)' --output text 2>"$err")"; then
      if [ "$ids" = 1 ]; then pass "instance profile $p holds its role"
      else fail "instance profile $p has no role"; hint "recreate the DRS service roles, then: aws drs initialize-service --region $REGION"; fi
    elif is_denied "$(cat "$err")"; then warn "cannot read instance profile $p (iam:GetInstanceProfile is not allowed)"
    else fail "instance profile $p does not exist"; hint "aws drs initialize-service --region $REGION creates the DRS service roles"; fi
    rm -f "$err"
  done
}

lab_quota_check() {
  local q used
  q="$(awsq service-quotas get-service-quota --service-code vpc --quota-code L-F678F1CE --query Quota.Value --output text 2>/dev/null || true)"
  used="$(awsq ec2 describe-vpcs --query 'length(Vpcs)' --output text 2>/dev/null || true)"
  if [[ "$q" =~ ^[0-9]+(\.[0-9]+)?$ && "$used" =~ ^[0-9]+$ ]]; then
    if [ "$used" -lt "${q%.*}" ]; then pass "VPC quota: $used of ${q%.*} used (the lab creates one)"
    else fail "VPC quota is full: $used of ${q%.*} used (the lab creates one)"; hint "delete an unused VPC or request a quota increase"; fi
  else warn "could not read the VPCs-per-Region quota (the lab creates one VPC)"; fi
}

terraform_dir_checks() {
  local d tfv tfr
  d="${TF_DIR_ARG:-$ROOT/examples/$MODE}"
  section "Terraform inputs ($d)"
  if [ ! -d "$d" ]; then fail "Terraform directory $d does not exist"; return 0; fi
  tfv="$d/terraform.tfvars"
  if [ ! -f "$tfv" ]; then
    warn "$tfv does not exist yet"; hint "cp $d/terraform.tfvars.example $tfv, then edit it"
  else
    pass "terraform.tfvars exists"
    # neither example has a default Region: it must be set, and it is the Region every script then works in
    tfr="$(sed -n 's/^[[:space:]]*region[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$tfv" | head -n 1)"
    if [ -n "$tfr" ] && [ -n "$REGION" ] && [ "$tfr" != "$REGION" ]; then
      warn "terraform.tfvars deploys to $tfr but this run checked $REGION"
      hint "check again with --region $tfr, or change region in $tfv"
    elif [ -n "$tfr" ]; then pass "terraform.tfvars sets region ($tfr)"
    elif [ -n "${TF_VAR_region:-}" ]; then pass "region comes from TF_VAR_region ($TF_VAR_region)"
    else fail "no Region for Terraform: region is required and has no default"; hint "region = \"<region>\" in $tfv"; fi
    if [ "$MODE" = lab ]; then
      if grep -Eq '^[[:space:]]*creator_tag[[:space:]]*=[[:space:]]*"[^"]+"' "$tfv" \
         && ! grep -Eq '^[[:space:]]*creator_tag[[:space:]]*=[[:space:]]*"your-username"' "$tfv"; then pass "terraform.tfvars sets creator_tag"
      else fail "terraform.tfvars does not set creator_tag to your own value (required)"; hint "creator_tag = \"<your name>\" in $tfv"; fi
    fi
  fi
}

existing_target_checks() {
  local out err p
  section "Your server, file system and secret (optional checks)"
  if [ -n "$INSTANCE_ID" ]; then
    err="$(mktemp)"
    if out="$(awsq ec2 describe-instances --instance-ids "$INSTANCE_ID" --query 'Reservations[0].Instances[0].[State.Name,Platform]' --output text 2>"$err")"; then
      case "$out" in
        running*windows*) pass "$INSTANCE_ID exists, is running and is Windows" ;;
        *windows*) warn "$INSTANCE_ID is Windows but not running ($out)" ;;
        *) fail "$INSTANCE_ID is not a Windows instance ($out); only Windows Server is supported" ;;
      esac
      p="$(awsq ssm describe-instance-information --filters "Key=InstanceIds,Values=$INSTANCE_ID" --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)"
      if [ "$p" = Online ]; then pass "$INSTANCE_ID is online in SSM"
      else warn "$INSTANCE_ID is not online in SSM (the DRS agent install becomes a manual step)"; hint "SSM Agent running and an instance profile with AmazonSSMManagedInstanceCore"; fi
    else fail "cannot find $INSTANCE_ID in $REGION: $(head -c 160 "$err" | tr '\r\n' '  ')"; fi
    rm -f "$err"
  else warn "server not checked: pass --instance-id i-... to check it"; fi
  if [ -n "$FSX_ID" ]; then
    err="$(mktemp)"
    if out="$(awsq fsx describe-file-systems --file-system-ids "$FSX_ID" --query 'FileSystems[0].[OntapConfiguration.DeploymentType,Lifecycle]' --output text 2>"$err")"; then
      case "$out" in
        MULTI_AZ*) pass "$FSX_ID is Multi-AZ ($out)" ;;
        *) fail "$FSX_ID is not Multi-AZ ($out): Multi-AZ is mandatory" ;;
      esac
    else fail "cannot read $FSX_ID: $(head -c 160 "$err" | tr '\r\n' '  ')"; fi
    rm -f "$err"
  else warn "file system not checked: pass --fsx-id fs-... to check it"; fi
  if [ -n "$SECRET_ARN" ]; then
    err="$(mktemp)"
    if awsq secretsmanager describe-secret --secret-id "$SECRET_ARN" --query Name --output text >/dev/null 2>"$err"; then
      pass "the ONTAP credentials secret exists (its content is not read; it needs the JSON keys username and password)"
    else fail "cannot read the secret: $(head -c 160 "$err" | tr '\r\n' '  ')"; fi
    rm -f "$err"
  else warn "ONTAP secret not checked: pass --ontap-secret-arn to check that it exists"; fi
}

CALLER_ARN="" REGION=""
aws_checks() {
  local err id
  section "AWS access"
  REGION="${REGION_ARG:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
  [ -n "$REGION" ] || REGION="$(aws configure get region 2>/dev/null || true)"
  if [ -n "$REGION" ]; then
    export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"; pass "Region $REGION"
  else
    fail "no Region set"; hint "pass --region, or export AWS_REGION, or aws configure set region <region>"
  fi
  export AWS_PAGER="" AWS_DEFAULT_OUTPUT=json
  err="$(mktemp)"
  if id="$(awsq sts get-caller-identity --output json 2>"$err")"; then
    CALLER_ARN="$(jq -r '.Arn' <<<"$id")"
    pass "credentials work: account $(jq -r '.Account' <<<"$id"), identity $CALLER_ARN"
  else
    fail "no working AWS credentials: $(head -c 200 "$err" | tr '\r\n' '  ')"
    hint "aws configure, aws sso login (named profile: export AWS_PROFILE=<name>), or aws login"
    rm -f "$err"; return 0
  fi
  rm -f "$err"
  [ -n "$REGION" ] || { warn "the Region-dependent checks (DRS) are skipped until a Region is set"; permission_checks; return 0; }
  PERM_FAIL_BASE=$FAIL_N
  permission_checks
  drs_checks
  [ "$MODE" = lab ] && { section "Lab capacity"; lab_quota_check; }
  [ "$MODE" != operator ] && terraform_dir_checks
  [ "$MODE" = existing ] && existing_target_checks
  return 0
}

# ---------------------------------------------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------------------------------------------
choose_mode() {
  local a
  if $INTERACTIVE; then
    printf 'What do you want to do?\n  1) lab       build the lab in a fresh AWS account\n  2) existing  protect your own Windows server\n  3) operator  run drills and recovery against an orchestrator that is already deployed\nChoose [2]: '
    read -r a || a=""
    case "$a" in 1|lab) MODE=lab ;; 3|operator) MODE=operator ;; *) MODE=existing ;; esac
  else
    MODE=existing; echo "mode not given: checking 'existing' (see --mode)"
  fi
}

next_step() { # a plain function: bash 3.2 cannot parse case patterns inside $( )
  case "$MODE" in
    lab) echo 'scripts/lab-up.sh --dry-run (docs/lab-guide.md)' ;;
    existing) echo 'terraform apply in examples/existing, then scripts/preflight.sh (docs/onboarding.md)' ;;
    *) echo 'scripts/drs-test.sh drill (docs/lab-guide.md)' ;;
  esac
}

summary() {
  section "Summary ($MODE)"
  printf '  %s%d passed%s, %s%d warnings%s, %s%d missing%s\n' "$C_G" "$PASS_N" "$C_Z" "$C_Y" "$WARN_N" "$C_Z" "$C_R" "$FAIL_N" "$C_Z"
  if [ "$FAIL_N" -gt 0 ]; then
    printf '\n  %sMissing (required):%s\n' "$C_R" "$C_Z"; printf '%s' "$MISSING" | sed 's/^/    - /'
  fi
  if [ "$WARN_N" -gt 0 ]; then
    printf '\n  %sRecommended or not verified:%s\n' "$C_Y" "$C_Z"; printf '%s' "$ADVISE" | sed 's/^/    - /'
  fi
  if [ "$FAIL_N" -eq 0 ]; then
    printf '\n  Nothing required is missing. Next: %s\n' "$(next_step)"
  fi
}

reexec_with_new_bash() {
  local nb
  [ -z "${PREREQS_REEXEC:-}" ] || return 0
  nb="$(command -v bash 2>/dev/null)" || return 0
  [ "$nb" != "$BASH" ] || return 0
  if [ "$("$nb" -c 'echo $((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1]))' 2>/dev/null || echo 0)" -ge 404 ]; then
    printf '\nContinuing under the newer bash %s\n' "$nb"
    PREREQS_REEXEC=1 exec "$nb" "$0" "${ORIG_ARGS[@]}" --mode "$MODE"
  fi
}

run_pass() {
  reset_counts; TRIED=""; INSTALLED_ANY=false; ASSUME_ALL=false
  printf '%sPrerequisite check%s: mode %s, %s\n' "$C_B" "$C_Z" "$MODE" "$(date '+%Y-%m-%d %H:%M:%S')"
  machine_checks
  if [ -n "$NEED_INSTALL" ]; then
    offer_installs
    if $INSTALLED_ANY; then
      case " $NEED_INSTALL " in *" bash "*) reexec_with_new_bash ;; esac
      printf '\n%sRe-checking the operator machine after the installs%s\n' "$C_B" "$C_Z"
      reset_counts; machine_checks
    fi
  fi
  if $MACHINE_ONLY; then :
  elif have aws && have jq; then aws_checks
  else section "AWS account"; warn "skipped: the AWS checks need the AWS CLI and jq on this machine"; fi
  summary
}

[ -n "$MODE" ] || choose_mode
set_tf_min
while :; do
  run_pass
  [ "$FAIL_N" -eq 0 ] && break
  if $INTERACTIVE && ! $ONCE; then
    printf '\nFix the items marked FAIL, then press Enter to check again (q to quit): '
    read -r a || break
    case "$a" in q|Q|quit) break ;; esac
    echo
    continue
  fi
  break
done
[ "$FAIL_N" -eq 0 ]
