#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
# Snapshot locks, the ladder, scratch volumes and backup jobs. The other parts are in the other test_lab_down*.sh files; fixtures are in lab_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"

# --- #180 step 0: snapshot locks must never leave the lab half deleted
SOON="$(date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%S+00:00)"; PAST=2000-01-01T00:00:00Z
MUT='^drs terminate|^drs disconnect|^drs delete|^ssm delete|^ec2 delete|destroy|lab_cleanup'
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'locked until' "$T/out" && grep -q -- '--wait-locks' "$T/out" \
  && ok "lock in the future: rc 3, nothing deleted, says when" || bad "locked refuse (rc=$RC)"
reset "$(jq -c --arg l "$PAST" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
z=$(line_of '^lambda invoke.*ontap_get'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$z" && -n "$t" ]] && (( z < t )) && grep -q '^ok: 0) lock check' "$T/out" \
  && ok "expired locks: step 0 before a, teardown runs" || bad "expired locks (rc=$RC z=$z t=$t)"
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && grep -q 'waiting' "$T/out" \
  && ok "--wait-locks waits for the lock, then tears down" || bad "--wait-locks (rc=$RC)"
# #319: with --ignore-lock-check a ladder that could not be detached keeps locking: --wait-locks must not wait for ever
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l] | .release_fails=true' <<<"$FULL")"; run lab-down.sh --yes --wait-locks --ignore-lock-check
[[ $RC -eq 3 ]] && grep -q 'could not be detached' "$T/out" && grep -q 'would never end' "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" && ok "--wait-locks with an undetached ladder: rc 3, no endless wait" \
  || bad "wait with an undetached ladder (rc=$RC)"
reset "$(jq -c '.snap_locks=["2099-01-01T00:00:00Z"]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'longer than' "$T/out" \
  && ok "lock beyond lock_max_hours: rc 3 even with --wait-locks" || bad "beyond cap (rc=$RC)"
# #268: a drill that passes during the wait extends its restore point's lock to now + lock_max_hours; that lock ends
# after lab-down's start + lock_max_hours but within lock_max_hours of the check that sees it, so it is waited out.
NOW=$(date -u +%s); L1="$(date -u -d "@$((NOW + 3500))" +%Y-%m-%dT%H:%M:%S+00:00)"
L2="$(date -u -d "@$((NOW + 3603))" +%Y-%m-%dT%H:%M:%S+00:00)"
reset "$(jq -c --arg a "$L1" --arg b "$L2" --arg p "$PAST" '.snap_locks=[$a,$a,$b,$p]' <<<"$FULL")"
EXTRA_ENV="FAKE_TF_LOCK_MAX_HOURS=1 LAB_DOWN_LOCK_SLEEP=5" run lab-down.sh --yes --wait-locks
[[ $RC -eq 0 ]] && ! grep -q 'longer than' "$T/out" && grep -q "waiting: a lab snapshot is locked until ${L2%+00:00}Z" "$T/out" \
  && grep -q '^terraform .*destroy' "$LOG" && ok "lock extended during the wait, within lock_max_hours of now: waited out (#268)" \
  || bad "extended lock during the wait (rc=$RC)"
NOW=$(date -u +%s); L3="$(date -u -d "@$((NOW + 3700))" +%Y-%m-%dT%H:%M:%S+00:00)"
reset "$(jq -c --arg a "$L3" '.snap_locks=[$a]' <<<"$FULL")"; EXTRA_ENV="FAKE_TF_LOCK_MAX_HOURS=1" run lab-down.sh --yes --wait-locks
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'longer than lock_max_hours (1 h)' "$T/out" \
  && ok "lock beyond now + lock_max_hours at the first check: rc 3, nothing changed" || bad "first-check cap (rc=$RC)"
reset "$(jq -c '.snap_locks=["garbage"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "unreadable lock: rc 3, nothing deleted" || bad "unreadable lock (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q -- '--ignore-lock-check' "$T/out" \
  && ok "lock check failed: rc 3, nothing deleted" || bad "check failed (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && ok "--ignore-lock-check proceeds" || bad "ignore (rc=$RC)"
# review #190: a failing `aws lambda invoke` (not a FunctionError) must not read as "no lock"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l] | .errors={"lambda invoke":"TooManyRequestsException"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'TooManyRequests' "$T/out" \
  && ok "lambda invoke error: rc 3, nothing deleted, error shown" || bad "invoke error (rc=$RC)"
reset "$(jq -c '.snap_locks=["2026-12-08T10:00:00"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "lock time without an offset: unreadable, rc 3" || bad "no offset (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
! grep -q 'no running snapshot lock' "$T/out" && grep -q 'not verified' "$T/out" && ok "--ignore-lock-check does not claim no lock" || bad "ignore wording"
JUST="$(date -u -d '-60 seconds' +%Y-%m-%dT%H:%M:%SZ)"  # expired, but within the margin
reset "$(jq -c --arg l "$JUST" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_LOCK_MARGIN=300" run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "lock within the safety margin still stops" || bad "margin (rc=$RC)"
# #183: the ladder keeps creating locked snapshots, so lab-down releases it (lab-only action) before it waits
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" && -n "$t" ]] && (( r < t )) && ok "--wait-locks releases the ladder before waiting and before step a" || bad "release with wait (rc=$RC r=$r t=$t)"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -q 'lab_release_ladder' "$LOG" && ok "lock without --wait-locks: ladder not released (nothing changed)" || bad "no release on stop (rc=$RC)"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p]' <<<"$FULL")"; run lab-down.sh --yes
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" ]] && (( r < t )) && ok "no running lock: ladder still released before teardown" || bad "release when free (rc=$RC)"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .release_fails=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'lab_release_ladder' "$T/out" && ok "release failure stops (rc 3)" || bad "release failure (rc=$RC)"
# review #191 C1: a failed lock check skipped with --ignore-lock-check must still release the ladder, or the
# Lambda is destroyed while the ladder keeps locking new snapshots and nothing can detach it on the rerun
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" && -n "$t" ]] && (( r < t )) && ok "--ignore-lock-check after a failed check still releases the ladder" || bad "ignore release (rc=$RC r=$r)"
reset "$(jq -c '.no_lambda=true' <<<"$FULL")"; run lab-down.sh --yes
grep -q 'ladder may still be attached' "$T/out" && grep -q 'snapshot-policy none' "$T/out" \
  && ok "missing Lambda: says the ladder may still be attached and how to detach it" || bad "missing lambda note"
# #186: an air-gapped backup vault cannot be deleted before its minimum retention; destroy must still succeed
AG='module.backup[0].aws_backup_logically_air_gapped_vault.this[0]'
reset "$FULL"; EXTRA_ENV="FAKE_TF_STATE_EXTRA=$AG" run lab-down.sh --yes
r=$(line_of "state rm .*aws_backup_logically_air_gapped_vault"); d=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$r" && -n "$d" ]] && (( r < d )) && grep -q 'air-gapped' "$T/out" && grep -q 'minimum retention' "$T/out" \
  && ok "air-gapped vault left out of destroy, named with why" || bad "air-gapped vault (rc=$RC r=$r d=$d)"
reset "$FULL"; run lab-down.sh --yes
! grep -q 'state rm' "$LOG" && ok "no air-gapped vault: no state rm" || bad "state rm without vault"
reset "$FULL"; run lab-down.sh --dry-run
grep -q '^0) ' "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run lists step 0" || bad "dry-run step 0"

# #186: scratch volumes drsfsxn_rt_* left by backup-restore-test.sh block the SVM delete; delete them before destroy
RT="$(jq -c '.restored=[["fsvol-0ccccccccccccccc1","drsfsxn_rt_1700000000","vu-r"]]' <<<"$FULL")"
reset "$RT"; run lab-down.sh --yes
v=$(line_of '^fsx delete-volume --volume-id fsvol-0ccccccccccccccc1'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$v" && -n "$f" ]] && (( v < f )) && [[ $(grep -c '^fsx delete-volume' "$LOG") -eq 1 ]] \
  && grep -q 'SkipFinalBackup=true' "$LOG" && grep -q 'file-system-id.*fs-0aaaaaaaaaaaaaaaa' "$LOG" \
  && ok "scratch drsfsxn_rt_* volume deleted (only it) before terraform destroy" || bad "scratch volume (rc=$RC v=$v f=$f)"
reset "$FULL"; run lab-down.sh --yes
! grep -q '^fsx delete-volume' "$LOG" && grep -q '^fsx describe-volumes' "$LOG" \
  && ok "no scratch volume: describe only, nothing deleted" || bad "no scratch volume"
reset "$(jq -c '.fsx_describe_err="AccessDenied"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -ne 0 ]] && grep -q 'FAILED: .*scratch' "$T/out" && ! grep -q '^fsx delete-volume' "$LOG" \
  && ok "scratch volume lookup error: reported FAILED, nothing deleted" || bad "scratch lookup error (rc=$RC)"
reset "$FULL"; run lab-down.sh --dry-run
grep -q 'drsfsxn_rt_' "$T/out" && ok "dry-run lists the scratch volume step" || bad "dry-run scratch step"

# #187: ladder_check samples (<prefix>/ladder) and backup restore test records (<prefix>/backup) are lab leftovers too
reset "$(jq -c '.params.ladder=["/drs-fsxn/ladder/app01_data"] | .params.backup=["/drs-fsxn/backup/app01_data"]' <<<"$FULL")"
run lab-down.sh --yes
grep -q 'delete-parameters --names /drs-fsxn/ladder/app01_data' "$LOG" && grep -q 'delete-parameters --names /drs-fsxn/backup/app01_data' "$LOG" \
  && ok "SSM ladder samples and backup test records deleted" || bad "ladder/backup params"
# #285: more than one page (10) of parameters under one path: every one is deleted, in batches of 10
reset "$(jq -c '.params.disks=[range(23) | "/drs-fsxn/disks/i-0\(.)"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $(jq '.params.disks | length' "$STATE") -eq 0 && $(grep -c '^ssm delete-parameters --names /drs-fsxn/disks/' "$LOG") -eq 3 ]] \
  && grep -q 'get-parameters-by-path --path /drs-fsxn/disks.*--output json' "$LOG" \
  && ok "23 parameters under one path: all deleted in 3 batches" || bad "paged params ($(jq -c '.params.disks' "$STATE"))"

# review #195 I4: the hourly ladder_check could freeze (extend) a lock while lab-down waits; its rule is disabled first
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
d=$(line_of '^events disable-rule --name drs-fsxn-ladder-check'); r=$(line_of 'lambda invoke.*lab_release_ladder')
[[ $RC -eq 0 && -n "$d" && -n "$r" ]] && (( d < r )) && ok "ladder-check rule disabled before the ladder is released" || bad "disable rule (rc=$RC d=$d r=$r)"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -q 'disable-rule' "$LOG" && ok "lock without --wait-locks: rule left enabled (nothing changed)" || bad "rule on stop"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .no_rule=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'skipped: 0) ladder-check rule' "$T/out" && ok "no ladder-check rule (older deployment): noted, teardown goes on" || bad "no rule (rc=$RC)"

# #222: a stop after the release must not claim that nothing was changed
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$p,$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && grep -q 'lab_release_ladder' "$LOG" && ! grep -q 'nothing was changed' "$T/out" \
  && grep -q 'ladder.*detached' "$T/out" && ! grep -qE "$MUT" "$LOG" \
  && ok "lock found after the release: the stop says the ladder was detached" || bad "stop after release (rc=$RC)"
# #222 (#202 review): the ladder is still released when the rule cannot be disabled; say what that causes
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .errors={"events disable-rule":"AccessDeniedException"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'lab_release_ladder' "$LOG" && grep -q 'LADDER DRIFT' "$T/out" \
  && ok "rule not disabled: the drift alerts it causes are named" || bad "disable-rule failure note (rc=$RC)"

# #222 M6: c2 does not keep polling a scratch volume whose delete was refused
RT='[["fsvol-0bbbbbbbbbbbbbbb1","drsfsxn_rt_1","vu-rt"]]'
# (#145: a2 and the volume list before f describe too, so compare with one poll: polling would add describes)
reset "$(jq -c --argjson r "$RT" '.restored=$r | .errors={"fsx delete-volume":"BadRequest) locked"}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_POLLS=1" run lab-down.sh --yes; d1=$(grep -c '^fsx describe-volumes' "$LOG")
reset "$(jq -c --argjson r "$RT" '.restored=$r | .errors={"fsx delete-volume":"BadRequest) locked"}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q 'FAILED: .*scratch' "$T/out" && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq $d1 ]] \
  && ok "refused scratch delete: reported, not polled (M6)" || bad "c2 polling ($(grep -c '^fsx describe-volumes' "$LOG") describes vs $d1, rc=$RC)"
reset "$(jq -c --argjson r "$RT" '.restored=$r' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'delete-volume --volume-id fsvol-0bbbbbbbbbbbbbbb1' "$LOG" \
  && ok "accepted scratch delete: waited until gone" || bad "c2 accepted delete (rc=$RC)"

# #222 M5: AWS Backup jobs still running on the lab file systems are reported before terraform destroy
JOB='[{"BackupJobId":"bj-1","State":"RUNNING","ResourceArn":"arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/fsvol-0aaaaaaaaaaaaaaa1"},
      {"BackupJobId":"bj-2","State":"RUNNING","ResourceArn":"arn:aws:fsx:us-east-1:123456789012:volume/fs-0dddddddddddddddd/fsvol-0ddddddddddddddd1"}]'
reset "$(jq -c --argjson j "$JOB" '.backup_jobs=$j' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_BACKUP_POLLS=2" run lab-down.sh --yes
b=$(line_of '^backup list-backup-jobs'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$b" && -n "$f" ]] && grep -q 'AWS Backup job.*bj-1' "$T/out" && ! grep -q 'bj-2' "$T/out" && (( b < f )) \
  && [[ $(grep -c '^backup list-backup-jobs' "$LOG") -eq 3 ]] && grep -q 'still running after the wait' "$T/out" \
  && ! grep -q 'stop-backup-job' "$T/out" \
  && ok "running backup job on a lab volume: waited for (bounded), reported, destroy still runs (M5, #253)" \
  || bad "backup jobs (rc=$RC b=$b f=$f)"
# #253: FSx backup jobs cannot be stopped; lab-down waits for one that ends, then destroys
reset "$(jq -c --argjson j "$JOB" '.backup_jobs=$j | .backup_job_lists=2' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_BACKUP_POLLS=10" run lab-down.sh --yes
b=$(grep -n '^backup list-backup-jobs' "$LOG" | tail -1 | cut -d: -f1); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$b" && -n "$f" ]] && (( b < f )) && [[ $(grep -c '^backup list-backup-jobs' "$LOG") -eq 3 ]] \
  && grep -q 'waiting for AWS Backup job.*bj-1' "$T/out" && grep -q '^ok: f) the AWS Backup jobs on lab volumes ended' "$T/out" \
  && ok "backup job that ends: waited for, then destroy (#253)" || bad "backup job ends (rc=$RC b=$b f=$f)"
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q 'AWS Backup job' "$T/out" && ok "no running backup job: nothing reported" || bad "no backup jobs (rc=$RC)"
finish
