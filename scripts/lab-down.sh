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

. "$(dirname "$0")/common.sh"
ok() { echo "ok: $*"; }
skipped() { echo "skipped: $*"; }

SRC="$(tf_out_opt source_instance_id)"
VPC="$(tf_out_opt vpc_id)"
CAN_AWS=true
[[ -n "$REGION" ]] || { CAN_AWS=false; skipped "no region (no Terraform outputs, no --region/AWS_REGION): AWS steps"; }
PREFIX="${PREFIX%/}"
echo "lab-down: region=${REGION:-none} instance=${SRC:-none} vpc=${VPC:-none} function=${FN:-none} prefix=${PREFIX:-none}"

SID=""      # DRS source server of the lab instance (any state)
if $CAN_AWS && [[ -n "$SRC" ]]; then
  SID="$(aws drs describe-source-servers --filters '{}' --output json 2>/dev/null | jq -r --arg i "$SRC" '
    [.items[]? | select(.sourceProperties.identificationHints.awsInstanceID == $i)] | .[0].sourceServerID // empty' || true)"
fi

# a) recovery instances
if [[ -z "$SID" ]]; then
  skipped "a) recovery instances: no DRS source server for the lab instance"
else
  RIDS="$(aws drs describe-recovery-instances --filters "sourceServerIDs=$SID" \
    --query 'items[].recoveryInstanceID' --output text 2>/dev/null || true)"
  RIDS="${RIDS//None/}"
  read -r -a RID_ARR <<<"$RIDS"
  if [[ ${#RID_ARR[@]} -eq 0 ]]; then
    skipped "a) recovery instances: none for $SID"
  elif aws drs terminate-recovery-instances --recovery-instance-ids "${RID_ARR[@]}" >/dev/null; then
    ok "a) terminate-recovery-instances requested (${#RID_ARR[@]})"
    for _ in $(seq 1 "${LAB_DOWN_POLLS:-30}"); do
      left="$(aws drs describe-recovery-instances --filters "sourceServerIDs=$SID" \
        --query 'items[].recoveryInstanceID' --output text 2>/dev/null || true)"
      [[ -z "${left//None/}" ]] && break
      sleep "${LAB_DOWN_SLEEP:-10}"
    done
  else
    skipped "a) terminate-recovery-instances failed (continuing)"
  fi
fi

# b) source server
if [[ -z "$SID" ]]; then
  skipped "b) DRS source server: none for the lab instance"
else
  if [[ -n "$(source_server_by_instance "$SRC" 2>/dev/null || true)" ]]; then
    aws drs disconnect-source-server --source-server-id "$SID" >/dev/null 2>&1 \
      && ok "b) disconnected $SID" || skipped "b) disconnect of $SID failed (continuing)"
  else
    skipped "b) $SID already disconnected"
  fi
  aws drs delete-source-server --source-server-id "$SID" >/dev/null 2>&1 \
    && ok "b) deleted source server $SID" || skipped "b) delete of $SID failed (continuing)"
fi

# c) lab_cleanup
if [[ -z "$FN" ]]; then
  skipped "c) lab_cleanup: no orchestrator function known"
elif ! $CAN_AWS || ! aws lambda get-function --function-name "$FN" --query Configuration.FunctionName --output text >/dev/null 2>&1; then
  skipped "c) lab_cleanup: Lambda $FN does not exist"
elif ( invoke_lambda "$(jq -cn --arg cg "$CG" '{action:"lab_cleanup",consistencyGroup:$cg}')" >/dev/null ); then
  ok "c) lab_cleanup for $CG"
else
  skipped "c) lab_cleanup failed (a remaining consistency group will block terraform destroy)"
fi

# d) SSM parameters, only under the lab's own prefix
if [[ -z "$PREFIX" || "$PREFIX" == "/" || ! "$PREFIX" =~ ^/[A-Za-z0-9_./-]+$ ]] || ! $CAN_AWS; then
  skipped "d) SSM parameters: no usable lab prefix"
else
  for sub in host disks; do
    names="$(aws ssm get-parameters-by-path --path "$PREFIX/$sub" --recursive \
      --query 'Parameters[].Name' --output text 2>/dev/null || true)"
    names="${names//None/}"
    read -r -a NAME_ARR <<<"$names"
    if [[ ${#NAME_ARR[@]} -eq 0 ]]; then skipped "d) no parameters under $PREFIX/$sub"; continue; fi
    for ((n = 0; n < ${#NAME_ARR[@]}; n += 10)); do
      aws ssm delete-parameters --names "${NAME_ARR[@]:n:10}" >/dev/null 2>&1 \
        && ok "d) deleted parameters under $PREFIX/$sub (batch $((n / 10 + 1)))" \
        || skipped "d) delete-parameters under $PREFIX/$sub failed (continuing)"
    done
  done
fi

# e) DRS default replication/conversion security groups of the lab VPC
if [[ -z "$VPC" ]] || ! $CAN_AWS; then
  skipped "e) DRS security groups: no lab VPC"
else
  SGS="$(aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$VPC" \
    --query 'SecurityGroups[].[GroupId,GroupName,Description]' --output json 2>/dev/null | jq -r '
    .[]? | select(((.[1] // "") + " " + (.[2] // "")) | test("(Replication|Conversion) Server Security Group"; "i")) | .[0]' || true)"
  if [[ -z "$SGS" ]]; then
    skipped "e) no DRS replication/conversion security groups in $VPC"
  else
    while IFS= read -r sg; do
      [[ "$sg" =~ ^sg-[0-9a-f]+$ ]] || continue
      aws ec2 delete-security-group --group-id "$sg" >/dev/null 2>&1 \
        && ok "e) deleted security group $sg" || skipped "e) security group $sg could not be deleted (in use?)"
    done <<<"$SGS"
  fi
fi

# f) terraform destroy
RC=0
if [[ -n "$(terraform -chdir="$TF_DIR" state list 2>/dev/null || true)" ]]; then
  if terraform -chdir="$TF_DIR" destroy -auto-approve -input=false; then ok "f) terraform destroy"
  else echo "error: f) terraform destroy failed" >&2; RC=1; fi
else
  skipped "f) terraform state is empty: nothing to destroy"
fi

# g) leftovers: list only
if $CAN_AWS; then
  echo "g) leftover DRS-managed EBS resources (NOT deleted; review, then delete them manually):"
  vols="$(aws ec2 describe-volumes --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Volumes[].[VolumeId,Size,State]' --output text 2>/dev/null || true)"
  snaps="$(aws ec2 describe-snapshots --owner-ids self --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Snapshots[].[SnapshotId,VolumeSize,State]' --output text 2>/dev/null || true)"
  [[ -n "$vols" ]] && sed 's/^/  volume   /;s/\t/  /g' <<<"$vols" | sed 's/$/ (id size-GiB state)/' || echo "  no volumes"
  [[ -n "$snaps" ]] && sed 's/^/  snapshot /;s/\t/  /g' <<<"$snaps" | sed 's/$/ (id size-GiB state)/' || echo "  no snapshots"
  echo "  note: this lists every DRS-tagged volume/snapshot in $REGION, not only the lab's; delete manually after review."
else
  skipped "g) leftover listing: no region"
fi

if [[ -z "$SRC$VPC$SID" && $RC -eq 0 ]]; then echo "lab-down: everything was already gone"; fi
exit $RC
