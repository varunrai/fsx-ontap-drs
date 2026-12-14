#!/usr/bin/env bash
# backup-restore-test.sh: prove the AWS Backup copy of a protected FSx volume restores (#180).
#   newest COMPLETED recovery point in the vault -> restore to a scratch volume drsfsxn_rt_<epoch> on the same SVM
#   -> compare its LUNs (names, sizes) with the production volume -> delete the scratch volume
#   -> record <prefix>/backup/<volume name> = {recoveryPoint, restoredAt, seconds, result} for the status page.
usage() {
  cat <<'EOF'
Usage: backup-restore-test.sh --volume-id fsvol-... --yes [--vault NAME] [--role-arn ARN] [--backend NAME]

Restores the newest completed recovery point of the volume to a new scratch volume drsfsxn_rt_<epoch> on the same
storage virtual machine, checks that it has the same LUNs with the same sizes, deletes the scratch volume (only a
volume named drsfsxn_rt_*), and records the result in SSM <prefix>/backup/<volume name>. Production is not touched.

  --volume-id ID   protected FSx volume (fsvol-...)
  --vault NAME     backup vault (default: Terraform output backup_vault_name)
  --role-arn ARN   IAM role for the restore (default: Terraform output backup_restore_role_arn)
  --backend NAME   the volume's file system in the orchestrator's backend registry (#125; default: the entry with
                   the volume's FSx id); a name of another file system is refused
  --yes            run it (it creates and deletes a volume and takes as long as the restore, often 10-60 minutes)

The same steps restore a recovery point for real: see the lab guide, "Restore from the AWS Backup copy".
Terraform outputs are read from TF_DIR (default examples/lab; existing servers: TF_DIR=examples/existing).
EOF
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
[[ $# -gt 0 ]] || { usage >&2; exit 2; }

VOL_ID="" VAULT="" ROLE="" YES=false
. "$(dirname "$0")/names.sh"   # valid_backend_name, for the argument checks
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --yes) YES=true; shift; continue ;;
    --volume-id|--vault|--role-arn|--region|--backend) [[ $# -ge 2 && -n "$2" ]] || bad "$1 needs a value" ;;
    *) bad "unknown argument '$1'" ;;
  esac
  case "$1" in
    --volume-id) VOL_ID="$2" ;; --vault) VAULT="$2" ;; --role-arn) ROLE="$2" ;; --region) REGION="$2" ;;
    --backend) valid_backend_name "$2" || bad "invalid --backend '$2' (a registry name)"
               export DRS_FSXN_BACKEND="$2" ;;
  esac
  shift 2
done
[[ "$VOL_ID" =~ ^fsvol-[0-9a-f]{17}$ ]] || bad "invalid or missing --volume-id '$VOL_ID'"
[[ -z "$VAULT" || "$VAULT" =~ ^[A-Za-z0-9_.-]{2,50}$ ]] || bad "invalid --vault '$VAULT'"
[[ -z "$ROLE" || "$ROLE" =~ ^arn:aws[a-z-]*:iam::[0-9]{12}:role/[A-Za-z0-9+=,.@_/-]+$ ]] \
  || bad "invalid --role-arn '$ROLE'"
$YES || bad "pass --yes to run the restore test"

. "$(dirname "$0")/common.sh"
require_region
VAULT="${VAULT:-$(tf_out_opt backup_vault_name)}"
ROLE="${ROLE:-$(tf_out_opt backup_restore_role_arn)}"
missing=""
for v in FN PREFIX VAULT ROLE; do [[ -n "${!v}" && "${!v}" != null ]] || missing+=" $v"; done
[[ -z "$missing" ]] \
  || die "unresolved:$missing (pass --vault/--role-arn, or set TF_DIR to a deployment with enable_backup)"

SLEEP="${BACKUP_RT_SLEEP:-30}" TIMEOUT="${BACKUP_RT_TIMEOUT:-7200}"
# volume_json <volume id>: the FSx volume as one JSON object (nothing when it does not exist)
volume_json() {
  aws fsx describe-volumes --volume-ids "$1" --output json | jq -c --arg id "$1" '.Volumes[] | select(.VolumeId == $id)'
}
luns_of() { # luns_of <ONTAP volume uuid> -> sorted [[path inside the volume, size]]
  invoke_lambda "$(with_backend "$(jq -cn --arg u "$1" '{action: "ontap_get", path: "/storage/luns",
    params: {"location.volume.uuid": $u, fields: "name,space.size"}}')")" \
    | jq -c '[.records[]? | [(.name | sub("^/vol/[^/]+"; "")), .space.size]] | sort'
}

PROD="$(volume_json "$VOL_ID")"; [[ -n "$PROD" ]] || die "volume $VOL_ID not found"
NAME="$(jq -r '.Name' <<<"$PROD")" ARN="$(jq -r '.ResourceARN' <<<"$PROD")"
PROD_UUID="$(jq -r '.OntapConfiguration.UUID' <<<"$PROD")"
[[ "$NAME" =~ ^[A-Za-z0-9_]+$ ]] || die "unexpected volume name '$NAME'"

# #222 M2 / #125: the LUNs are read, and the result recorded, through the volume's own file system: the backend
# registry entry with its FSx id (a --backend must agree), or in the single form the one file system it serves.
VOL_FS="$(jq -r '.FileSystemId // ""' <<<"$PROD")"
FSX_ID="$VOL_FS"
resolve_backend
if [[ -n "$BACKEND" ]]; then
  log "$VOL_ID is on file system $VOL_FS (backend $BACKEND, prefix $PREFIX)"
else
  primary="$(tf_out_opt fsx_file_system_id)"
  [[ -z "$VOL_FS" || -z "$primary" || "$primary" == null || "$primary" == "$VOL_FS" ]] \
    || die "$VOL_ID is on file system $VOL_FS, but orchestrator $FN manages $primary and no other file system;" \
      "set DRS_FSXN_FN and DRS_FSXN_PREFIX to the deployment that manages $VOL_FS"
fi
RP="" RESULT=fail REASON="" SECONDS_TAKEN=0 STARTED="$(date -u +%s)"

RECORDED=false SCRATCH_ID="" SCRATCH_OK=false DELETED=false ERR_LINE=""
# record: write the result to SSM <prefix>/backup/<volume name> (the status page reads it) and print it.
record() {
  local v
  RECORDED=true
  v="$(jq -cn --arg rp "$RP" --arg at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson s "$SECONDS_TAKEN" \
    --arg r "$RESULT" --arg why "$REASON" \
    '{recoveryPoint: $rp, restoredAt: $at, seconds: $s, result: $r} + (if $why == "" then {} else {reason: $why} end)')"
  aws ssm put-parameter --name "$PREFIX/backup/$NAME" --type String --overwrite --value "$v" >/dev/null \
    || log "WARNING: could not record the result in $PREFIX/backup/$NAME"
  echo "result: $v"
}
finish() { record; [[ "$RESULT" == pass ]]; exit $?; }   # record, then exit 0 on pass and 1 otherwise
# delete_scratch: delete the restored volume, only once and only after it was checked to be our drsfsxn_rt_* volume
delete_scratch() {
  { $SCRATCH_OK && ! $DELETED; } || return 0
  DELETED=true
  if aws fsx delete-volume --volume-id "$SCRATCH_ID" --ontap-configuration SkipFinalBackup=true >/dev/null; then
    log "deleting scratch volume $SCRATCH_ID ($SCRATCH)"
  else
    RESULT=fail; REASON="${REASON:+$REASON; }could not delete scratch volume $SCRATCH_ID; delete it by hand"
  fi
}
# Any error that ends the script early (set -e, die) still cleans up and records a fail, so the status page never keeps
# showing an older result.
trap 'ERR_LINE=$LINENO' ERR
on_exit() {
  local rc=$?
  $RECORDED && return
  RESULT=fail REASON="${REASON:-unexpected error (exit $rc${ERR_LINE:+, line $ERR_LINE}); see the output above}"
  delete_scratch
  record
  exit 1
}
trap on_exit EXIT

# #197: list by vault; for FSx, list-recovery-points-by-resource does not return BackupVaultName
RP="$(aws backup list-recovery-points-by-backup-vault --backup-vault-name "$VAULT" --by-resource-arn "$ARN" \
  --output json | jq -r '
  [.RecoveryPoints[]? | select(.Status == "COMPLETED")] | sort_by(.CreationDate) | last
  | .RecoveryPointArn // empty')"
if [[ -z "$RP" ]]; then REASON="no completed recovery point of $NAME in $VAULT"; log "$REASON"; finish; fi
log "restoring $RP"

SCRATCH="drsfsxn_rt_$(date -u +%s)"
# #197: the returned metadata also holds FileSystemId, Lifecycle, VolumeId and VolumeType, which start-restore-job
# refuses ("unknown keys"); keep only the keys it accepts. OntapConfiguration is a JSON string: the scratch volume
# gets its own junction path inside it. The list is fixed on purpose (#222): a key AWS adds later is dropped, and if
# start-restore-job then requires it, the run fails with its error and records a fail; add the key here then.
META="$(aws backup get-recovery-point-restore-metadata --backup-vault-name "$VAULT" --recovery-point-arn "$RP" \
  --output json \
  | jq -c --arg n "$SCRATCH" '.RestoreMetadata
      | with_entries(select(.key | IN("Name", "OntapConfiguration", "aws:backup:request-id")))
      | .Name = $n
      | if (.OntapConfiguration | type) == "string"
        then .OntapConfiguration |= ((try fromjson catch null) as $o
          | if $o then ($o + {JunctionPath: ("/" + $n)} | tojson) else . end)
        else . end')"
JOB="$(aws backup start-restore-job --recovery-point-arn "$RP" --iam-role-arn "$ROLE" --resource-type FSx \
  --metadata "$META" --output json | jq -r '.RestoreJobId')"
[[ -n "$JOB" && "$JOB" != null ]] || { REASON="start-restore-job returned no job id"; finish; }

job="" status="" errs=0
while :; do
  if ! job="$(aws backup describe-restore-job --restore-job-id "$JOB" --output json)"; then
    errs=$((errs + 1))   # a throttle or a network error: try again, give up after 5 in a row
    if (( errs >= 5 )); then
      REASON="describe-restore-job $JOB failed $errs times; check the job and delete its volume"; finish
    fi
    sleep "$SLEEP"; continue
  fi
  errs=0
  status="$(jq -r '.Status' <<<"$job")"
  case "$status" in COMPLETED|FAILED|ABORTED) break ;; esac
  if (( $(date -u +%s) - STARTED > TIMEOUT )); then
    REASON="restore job $JOB still $status after ${TIMEOUT}s; check it and delete its volume"; finish
  fi
  sleep "$SLEEP"
done
SECONDS_TAKEN=$(( $(date -u +%s) - STARTED ))
if [[ "$status" != COMPLETED ]]; then
  REASON="restore job $JOB $status: $(jq -r '.StatusMessage // ""' <<<"$job")"; finish
fi

SCRATCH_ID="$(jq -r '.CreatedResourceArn // ""' <<<"$job")"; SCRATCH_ID="${SCRATCH_ID##*/}"
if [[ ! "$SCRATCH_ID" =~ ^fsvol-[0-9a-f]{17}$ ]]; then
  REASON="restore job $JOB names no FSx volume ('$SCRATCH_ID'); check it by hand"; finish
fi
if ! RESTORED="$(volume_json "$SCRATCH_ID")" || [[ -z "$RESTORED" ]]; then
  REASON="could not describe the restored volume $SCRATCH_ID; not deleting it, check it by hand"
  REASON+=" (it should be $SCRATCH)"; finish
fi
# #222 M3: only the exact name this run asked for, never another run's drsfsxn_rt_* volume.
got="$(jq -r '.Name // ""' <<<"$RESTORED")"
if [[ "$got" != "$SCRATCH" ]]; then
  REASON="restored volume $SCRATCH_ID is named '$got', not $SCRATCH; not deleting it, check it by hand"; finish
fi
SCRATCH_OK=true

# pass: the restored volume has the same LUNs (paths inside the volume and sizes) as production, and at least one.
if want="$(luns_of "$PROD_UUID")" && got="$(luns_of "$(jq -r '.OntapConfiguration.UUID' <<<"$RESTORED")")"; then
  if [[ "$want" != "[]" && "$want" == "$got" ]]; then RESULT=pass
  else REASON="LUNs differ: production $want, restored $got"; fi
else
  REASON="could not read the LUNs through the orchestrator Lambda"
fi

delete_scratch
finish
