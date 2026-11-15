#!/usr/bin/env bash
# Tear the lab down in dependency order. DRS creates resources Terraform does not know about and
# they block `terraform destroy`, so each is removed first; every step tolerates "not found".
#   a) terminate DRS recovery instances of the lab source server
#   b) disconnect + delete the DRS source server of the lab instance
#   c) Lambda lab_cleanup (a consistency group blocks FSx volume deletion)
#   d) delete SSM parameters under <prefix>/host and <prefix>/disks
#   e) delete the DRS default replication/conversion security groups in the lab VPC
#   f) terraform destroy
#   g) LIST (never delete) leftover DRS-tagged EBS volumes and snapshots
# Everything is derived from the lab Terraform outputs; nothing else is ever targeted.
set -euo pipefail
usage() {
  cat <<USAGE
Usage: $0 [--yes] [--dry-run] [--region <region>]
  --yes        confirm the destructive teardown (or set CONFIRM=yes)
  --dry-run    print the planned steps and resolved names; call no aws/terraform command
  --region     AWS region (default: REGION, Terraform output, AWS_REGION)
Without --yes the plan is printed and the script exits 2. Terraform outputs come from TF_DIR (default examples/lab).
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
YES=false DRY=false
[[ "${CONFIRM:-}" == yes ]] && YES=true
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --yes) YES=true; shift ;;
    --dry-run) DRY=true; shift ;;
    --region) [[ $# -ge 2 && -n "$2" ]] || bad "--region needs a value"; REGION="$2"; shift 2 ;;
    *) bad "unknown argument '$1'" ;;
  esac
done

CG=cg_app01
print_plan() { # no aws/terraform calls: names come from the environment or are shown as their Terraform output
  local region="${REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
  local tfd="${TF_DIR:-examples/lab}"
  echo "lab-down plan (Terraform dir: $tfd)"
  echo "region:               ${region:-(terraform output region)}"
  echo "lab instance:         (terraform output source_instance_id)"
  echo "lab VPC:              (terraform output vpc_id)"
  echo "orchestrator Lambda:  ${DRS_FSXN_FN:-(terraform output orchestrator_function)}"
  echo "SSM prefix:           ${DRS_FSXN_PREFIX:-(terraform output param_prefix)}"
  echo "consistency group:    $CG"
  echo "a) terminate DRS recovery instances of the lab source server"
  echo "b) disconnect and delete the DRS source server of the lab instance"
  echo "c) Lambda lab_cleanup for consistency group $CG (only if the Lambda exists)"
  echo "d) delete SSM parameters under <prefix>/host and <prefix>/disks"
  echo "e) delete DRS default Replication/Conversion Server security groups in the lab VPC"
  echo "f) terraform destroy"
  echo "g) list (never delete) leftover EBS volumes/snapshots tagged AWSElasticDisasterRecoveryManaged"
}
if $DRY; then print_plan; echo "dry-run: nothing was called"; exit 0; fi
if ! $YES; then print_plan; echo "refusing to run: this is destructive; pass --yes (or CONFIRM=yes), or --dry-run" >&2; exit 2; fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TF_DIR="${TF_DIR:-$HERE/../examples/lab}"
# Terraform needs init to read outputs/state; do it first (a missing .terraform must not look like "already destroyed").
if [[ -d "$TF_DIR" && ! -d "$TF_DIR/.terraform" ]]; then
  terraform -chdir="$TF_DIR" init -input=false >/dev/null 2>&1 \
    || { echo "FAILED: terraform init in $TF_DIR failed; cannot read state or outputs" >&2; exit 1; }
fi
. "$HERE/common.sh"
ok() { echo "ok: $*"; }
skipped() { echo "skipped: $*"; }
FAILS=() RETRY=false
failed() { echo "FAILED: $1"; FAILS+=("$2"); }
NOTFOUND='NotFound|does not exist|not found|ParameterNotFound|ResourceNotFoundException|No state file'
# aws_try <cmd...>: stdout -> AOUT, stderr -> AERR, status -> ARC (never aborts the script)
aws_try() {
  local e; e="$(mktemp)"; ARC=0
  AOUT="$("$@" 2>"$e")" || ARC=$?
  AERR="$(tr '\n' ' ' <"$e")"; rm -f "$e"
}
is_notfound() { grep -Eiq "$NOTFOUND" <<<"$AERR"; }
# step_result <label> <step-letter> <done-msg>: classify the last aws_try
step_result() {
  if [[ $ARC -eq 0 ]]; then ok "$1 $3"; return 0; fi
  if is_notfound; then skipped "$1 not found ($AERR)"; return 0; fi
  failed "$1 ($AERR)" "$2"; return 1
}

SRC="$(tf_out_opt source_instance_id)"
VPC="$(tf_out_opt vpc_id)"
CAN_AWS=true
[[ -n "$REGION" ]] || { CAN_AWS=false; skipped "no region (no Terraform outputs, no --region/AWS_REGION): AWS steps"; }
PREFIX="${PREFIX%/}"
echo "lab-down: region=${REGION:-none} instance=${SRC:-none} vpc=${VPC:-none} function=${FN:-none} prefix=${PREFIX:-none}"

if $CAN_AWS; then
  aws_try aws sts get-caller-identity --query Arn --output text
  if [[ $ARC -ne 0 ]]; then echo "ERROR: AWS credentials are not valid or expired (sts get-caller-identity failed); nothing was changed" >&2; exit 1; fi
fi

SID="" SERVER_STATE=""      # DRS source server of the lab instance (any state)
LOOKUP_OK=true
if $CAN_AWS && [[ -n "$SRC" ]]; then
  aws_try aws drs describe-source-servers --filters '{}' --output json
  if [[ $ARC -ne 0 ]] && ! is_notfound; then
    failed "drs describe-source-servers ($AERR)" "lookup"; LOOKUP_OK=false
  elif [[ $ARC -eq 0 ]]; then
    SID="$(jq -r --arg i "$SRC" '[.items[]? | select(.sourceProperties.identificationHints.awsInstanceID == $i)] | .[0].sourceServerID // empty' <<<"$AOUT")"
    [[ -n "$SID" ]] && SERVER_STATE="$(jq -r --arg s "$SID" '.items[] | select(.sourceServerID == $s) | .dataReplicationInfo.dataReplicationState // ""' <<<"$AOUT")"
  fi
fi

# a) recovery instances
if ! $LOOKUP_OK; then
  skipped "a) recovery instances: source-server lookup failed"
elif [[ -z "$SID" ]]; then
  skipped "a) recovery instances: no DRS source server for the lab instance"
else
  aws_try aws drs describe-recovery-instances --filters "sourceServerIDs=$SID" --query 'items[].recoveryInstanceID' --output text
  if [[ $ARC -ne 0 ]]; then
    step_result "a) describe-recovery-instances" a "" || true
  else
    RIDS="${AOUT//None/}"
    read -r -a RID_ARR <<<"$RIDS"
    if [[ ${#RID_ARR[@]} -eq 0 ]]; then
      skipped "a) recovery instances: none for $SID"
    else
      aws_try aws drs terminate-recovery-instances --recovery-instance-ids "${RID_ARR[@]}"
      if step_result "a) terminate-recovery-instances" a "requested (${#RID_ARR[@]})"; then
        for _ in $(seq 1 "${LAB_DOWN_POLLS:-30}"); do
          left="$(aws drs describe-recovery-instances --filters "sourceServerIDs=$SID" \
            --query 'items[].recoveryInstanceID' --output text 2>/dev/null || true)"
          [[ -z "${left//None/}" ]] && break
          sleep "${LAB_DOWN_SLEEP:-10}"
        done
      fi
    fi
  fi
fi

# b) source server
if ! $LOOKUP_OK; then
  skipped "b) DRS source server: lookup failed"
elif [[ -z "$SID" ]]; then
  skipped "b) DRS source server: none for the lab instance"
else
  if [[ "$SERVER_STATE" != DISCONNECTED ]]; then
    aws_try aws drs disconnect-source-server --source-server-id "$SID"
    step_result "b) disconnect-source-server $SID" b "disconnected $SID" || true
  else
    skipped "b) $SID already disconnected"
  fi
  aws_try aws drs delete-source-server --source-server-id "$SID"
  step_result "b) delete-source-server $SID" b "deleted source server $SID" || true
fi

# c) lab_cleanup
if [[ -z "$FN" ]] || ! $CAN_AWS; then
  skipped "c) lab_cleanup: no orchestrator function known"
else
  aws_try aws lambda get-function --function-name "$FN" --query Configuration.FunctionName --output text
  if [[ $ARC -ne 0 ]]; then
    if is_notfound; then skipped "c) lab_cleanup: Lambda $FN does not exist"
    else failed "c) lambda get-function ($AERR)" c; fi
  else
    ARC=0; AERR="$( ( invoke_lambda "$(jq -cn --arg cg "$CG" '{action:"lab_cleanup",consistencyGroup:$cg}')" >/dev/null ) 2>&1 | tr '\n' ' ')" || true
    # invoke_lambda dies with ERROR: on failure; success leaves only log noise
    if grep -q 'ERROR:' <<<"$AERR"; then ARC=1; fi
    step_result "c) lab_cleanup" c "lab_cleanup for $CG (a remaining consistency group would block terraform destroy)" || true
  fi
fi

# d) SSM parameters, only under the lab's own prefix
if [[ -z "$PREFIX" || "$PREFIX" == "/" || ! "$PREFIX" =~ ^/[A-Za-z0-9_./-]+$ ]] || ! $CAN_AWS; then
  skipped "d) SSM parameters: no usable lab prefix"
else
  for sub in host disks; do
    aws_try aws ssm get-parameters-by-path --path "$PREFIX/$sub" --recursive --query 'Parameters[].Name' --output text
    if [[ $ARC -ne 0 ]]; then step_result "d) get-parameters-by-path $PREFIX/$sub" d "" || true; continue; fi
    names="${AOUT//None/}"
    read -r -a NAME_ARR <<<"$names"
    if [[ ${#NAME_ARR[@]} -eq 0 ]]; then skipped "d) no parameters under $PREFIX/$sub"; continue; fi
    for ((n = 0; n < ${#NAME_ARR[@]}; n += 10)); do
      aws_try aws ssm delete-parameters --names "${NAME_ARR[@]:n:10}"
      step_result "d) delete-parameters under $PREFIX/$sub" d "deleted parameters under $PREFIX/$sub (batch $((n / 10 + 1)))" || true
    done
  done
fi

# e) DRS default replication/conversion security groups of the lab VPC
if [[ -z "$VPC" ]] || ! $CAN_AWS; then
  skipped "e) DRS security groups: no lab VPC"
else
  aws_try aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$VPC" \
    --query 'SecurityGroups[].[GroupId,GroupName,Description]' --output json
  if [[ $ARC -ne 0 ]]; then
    step_result "e) describe-security-groups" e "" || true
  else
    SGS="$(jq -r '.[]? | select(((.[1] // "") + " " + (.[2] // "")) | test("(Replication|Conversion) Server Security Group"; "i")) | .[0]' <<<"$AOUT")"
    if [[ -z "$SGS" ]]; then
      skipped "e) no DRS replication/conversion security groups in $VPC"
    else
      while IFS= read -r sg; do
        [[ "$sg" =~ ^sg-[0-9a-f]+$ ]] || continue
        aws_try aws ec2 delete-security-group --group-id "$sg"
        if [[ $ARC -ne 0 ]] && grep -q 'DependencyViolation' <<<"$AERR"; then
          echo "retry later: e) security group $sg still has dependencies (replication ENIs draining); rerun lab-down in a few minutes"
          RETRY=true
        else
          step_result "e) delete-security-group $sg" e "deleted security group $sg" || true
        fi
      done <<<"$SGS"
    fi
  fi
fi

# f) terraform destroy
err="$(mktemp)"; trc=0
STATE_LIST="$(terraform -chdir="$TF_DIR" state list 2>"$err")" || trc=$?
if [[ $trc -ne 0 ]] && ! grep -Eiq 'No state file' "$err"; then
  failed "terraform state list failed ($(tr '\n' ' ' <"$err")); not treating it as already destroyed" f
elif [[ $trc -eq 0 && -n "$STATE_LIST" ]]; then
  if terraform -chdir="$TF_DIR" destroy -auto-approve -input=false; then ok "f) terraform destroy"
  else failed "terraform destroy failed" f; fi
else
  skipped "f) terraform state is empty: nothing to destroy"
fi
rm -f "$err"

# g) leftovers: list only
if $CAN_AWS; then
  echo "g) leftover DRS-managed EBS resources (NOT deleted; review, then delete them manually):"
  aws_try aws ec2 describe-volumes --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Volumes[].[VolumeId,Size,State]' --output text
  if [[ $ARC -ne 0 ]]; then failed "g) describe-volumes ($AERR)" g
  elif [[ -n "$AOUT" ]]; then sed 's/^/  volume   /;s/\t/  /g;s/$/ (id size-GiB state)/' <<<"$AOUT"; else echo "  no volumes"; fi
  aws_try aws ec2 describe-snapshots --owner-ids self --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Snapshots[].[SnapshotId,VolumeSize,State]' --output text
  if [[ $ARC -ne 0 ]]; then failed "g) describe-snapshots ($AERR)" g
  elif [[ -n "$AOUT" ]]; then sed 's/^/  snapshot /;s/\t/  /g;s/$/ (id size-GiB state)/' <<<"$AOUT"; else echo "  no snapshots"; fi
  echo "  note: this lists every DRS-tagged volume/snapshot in $REGION, not only the lab's; delete manually after review."
else
  skipped "g) leftover listing: no region"
fi

if [[ ${#FAILS[@]} -gt 0 ]]; then
  echo "lab-down: FAILED steps: ${FAILS[*]} (teardown is incomplete; fix the errors above and rerun)" >&2
  exit 1
fi
$RETRY && echo "lab-down: some items need a retry later; rerun this script"
if [[ -z "$SRC$VPC$SID" ]] && ! $RETRY; then echo "lab-down: everything was already gone"; fi
exit 0
