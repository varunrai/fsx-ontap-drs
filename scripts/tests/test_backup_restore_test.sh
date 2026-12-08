#!/usr/bin/env bash
# Hermetic tests for scripts/backup-restore-test.sh (#180 phase 6): fake aws and terraform, no network.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
V=fsvol-0aaaaaaaaaaaaaaa1
ARGS=(--volume-id "$V" --vault lab-vault --role-arn arn:aws:iam::123456789012:role/lab-backup)
st() { jq -c "$1" "$STATE"; }
param() { jq -r '[.puts[]? | select(.name == "/drs-fsxn/backup/app01_data") | .value] | last // empty' "$STATE"; }

reset "$FULL"; run backup-restore-test.sh --help
[[ $RC -eq 0 && ! -s "$LOG" ]] && grep -q Usage "$T/out" && ok "--help rc 0" || bad "--help (rc=$RC)"
reset "$FULL"; run backup-restore-test.sh "${ARGS[@]}"
[[ $RC -eq 2 && ! -s "$LOG" ]] && grep -q -- '--yes' "$T/out" && ok "no --yes: rc 2, no aws call" || bad "no --yes (rc=$RC)"
reset "$FULL"; run backup-restore-test.sh --volume-id 'fsvol-1;x' --vault lab-vault --role-arn x --yes
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "bad volume id: rc 2" || bad "bad id (rc=$RC)"

reset "$FULL"; EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
p="$(param)"
[[ $RC -eq 0 ]] && [[ "$(jq -r .result <<<"$p")" == pass ]] && [[ "$(jq -r .recoveryPoint <<<"$p")" == *rp-new ]] \
  && jq -e '.restoredAt and (.seconds | type == "number")' <<<"$p" >/dev/null \
  && ok "happy path: newest completed point of this vault, result pass recorded" || bad "happy (rc=$RC p=$p)"
[[ "$(st '.restore_meta.Name')" == '"drsfsxn_rt_'* ]] && [[ "$(st '.restore_meta.OntapConfiguration | fromjson | .JunctionPath')" == '"/drsfsxn_rt_'* ]] \
  && ok "restores to a scratch volume drsfsxn_rt_<epoch>" || bad "scratch name $(st .restore_meta)"
[[ "$(st '.restore_meta | keys')" == '["Name","OntapConfiguration","aws:backup:request-id"]' ]] \
  && ok "restore metadata: only the keys start-restore-job accepts (#197)" || bad "metadata keys $(st '.restore_meta | keys')"
grep -q 'backup list-recovery-points-by-backup-vault --backup-vault-name lab-vault --by-resource-arn arn:aws:fsx' "$LOG" \
  && ok "recovery points listed by vault and resource (#197)" || bad "recovery point listing"
[[ "$(st '.deleted_vols')" == '["fsvol-0bbbbbbbbbbbbbbb1"]' ]] && grep -q 'SkipFinalBackup=true' "$LOG" \
  && ok "scratch volume deleted (and only it)" || bad "delete $(st .deleted_vols)"

reset "$(jq -c '.rt_luns=[{"name":"/vol/drsfsxn_rt_x/lun0","space":{"size":1}}]' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 && "$(jq -r .result <<<"$(param)")" == fail && "$(st '.deleted_vols')" == '["fsvol-0bbbbbbbbbbbbbbb1"]' ]] \
  && ok "LUN size mismatch: result fail, scratch still deleted, rc 1" || bad "mismatch (rc=$RC)"
reset "$(jq -c '.rt_luns=[]' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 && "$(jq -r .result <<<"$(param)")" == fail ]] && ok "no LUNs restored: fail" || bad "no luns (rc=$RC)"

reset "$(jq -c '.restored_name="app01_data"' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 ]] && ! grep -q '^fsx delete-volume' "$LOG" && ok "restored volume not named drsfsxn_rt_*: never deleted" || bad "name guard (rc=$RC)"

reset "$(jq -c '.recovery_points=[]' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 && "$(jq -r .result <<<"$(param)")" == fail ]] && ! grep -q 'start-restore-job' "$LOG" \
  && ok "no completed recovery point: fail recorded, no restore" || bad "no point (rc=$RC)"
reset "$(jq -c '.restore_status="FAILED"' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 && "$(jq -r .result <<<"$(param)")" == fail ]] && ! grep -q '^fsx delete-volume' "$LOG" \
  && ok "restore job failed: fail recorded, nothing deleted" || bad "job failed (rc=$RC)"

# review I1: an unexpected AWS or Lambda error still records fail, and a restored scratch volume is still deleted
reset "$(jq -c '.errors={"backup start-restore-job":"InvalidParameterValueException"}' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
p="$(param)"
[[ $RC -eq 1 && "$(jq -r .result <<<"$p")" == fail ]] && jq -e '.reason | test("unexpected error")' <<<"$p" >/dev/null \
  && ! grep -q '^fsx delete-volume' "$LOG" && ok "start-restore-job error: fail recorded with a reason, nothing deleted" \
  || bad "start error (rc=$RC p=$p)"
reset "$(jq -c '.errors_once={"backup describe-restore-job":"ThrottlingException"}' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 0 && "$(jq -r .result <<<"$(param)")" == pass ]] && ok "one describe-restore-job throttle is retried" \
  || bad "throttle (rc=$RC p=$(param))"
reset "$(jq -c '.ontap_fail=["/storage/luns"]' <<<"$FULL")"
EXTRA_ENV="BACKUP_RT_SLEEP=0" run backup-restore-test.sh "${ARGS[@]}" --yes
[[ $RC -eq 1 && "$(jq -r .result <<<"$(param)")" == fail && "$(st '.deleted_vols')" == '["fsvol-0bbbbbbbbbbbbbbb1"]' ]] \
  && [[ $(grep -c '^ssm put-parameter' "$LOG") -eq 1 ]] \
  && ok "LUN read fails after the restore: fail recorded once, scratch volume deleted" || bad "lun read error (rc=$RC $(st .deleted_vols))"
exit $fail
