#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
# Drill clones, running DRS jobs, tagged leftovers and failback. The other parts are in the other test_lab_down*.sh files; fixtures are in lab_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"

# --- #145: drill clones still in the SVM make terraform destroy's SVM delete fail; a2 tears them down and waits
DI=i-0eeeeeeeeeeeeeeee; DV=fsvol-0ddddddddddddddd1; DN=drl_0eeeeeeeeeeeeeeee_app01_data
DRILL() { jq -c --arg v "$DV" --arg n "$DN" '.drill_clones=[[$v,$n,"vu-d"]]' <<<"$FULL"; }
TD='lambda invoke.*"action":"teardown","instanceId":"i-0eeeeeeeeeeeeeeee"'
reset "$FULL"; run lab-down.sh --dry-run
b=$(grep -n -m1 '^b) ' "$T/out" | cut -d: -f1); a2=$(grep -n -m1 '^a2) ' "$T/out" | cut -d: -f1); c=$(grep -n -m1 '^c) ' "$T/out" | cut -d: -f1)
[[ -n "$b" && -n "$a2" && -n "$c" ]] && (( b < a2 && a2 < c )) && grep -q 'non-root volumes' "$T/out" && [[ ! -s "$LOG" ]] \
  && ok "#145 dry-run: a2 between b and c, f names the non-root volumes" || bad "#145 dry-run order (b=$b a2=$a2 c=$c)"
# an active drill: torn down through the orchestrator after b and before c, waited for, then destroy runs
reset "$(jq -c '.drill_lag=2' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
x=$(line_of '^drs delete-source-server'); td=$(line_of "$TD"); c=$(line_of '^lambda invoke.*lab_cleanup'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$x" && -n "$td" && -n "$c" && -n "$f" ]] && (( x < td && td < c && c < f )) \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -ge 4 ]] && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && grep -q '^ok: a2) the drill clones are gone' "$T/out" \
  && ok "#145 active drill: teardown after b, waited until FSx no longer lists the clone, then destroy" \
  || bad "#145 active drill (rc=$RC x=$x td=$td c=$c f=$f)"
# an instance already gone from EC2 (not found) is torn down too
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"not-found"}' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q "$TD" "$LOG" && ok "#145 drill instance not found: torn down" || bad "#145 not found (rc=$RC)"
# the clone is still listed after the wait: FAILED, named, and terraform destroy is not run
reset "$(jq -c '.drill_lag=100' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=2" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "^FAILED: a2) drill clone volumes still present: $DN ($DV)" "$T/out" \
  && grep -q '^FAILED: f) terraform destroy not run' "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 5 ]] \
  && ok "#145 clone still listed after LAB_DOWN_POLLS: named, destroy not run, rc 1" || bad "#145 timeout (rc=$RC)"
# a drill whose instance still runs is not torn down (and not waited for); destroy is not run
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"running"}' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q '"action":"teardown"' "$LOG" && grep -q "^skipped: a2) drill of $DI: its instance is running" "$T/out" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 3 ]] && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 running drill instance: not torn down, not polled, destroy not run" || bad "#145 running (rc=$RC)"
# a clone held by a snapshot lock (#201): reported, not waited for, destroy not run
reset "$(jq -c --arg i "$DI" '.drill_held=[$i]' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^skipped: a2) teardown of the drill.*held by a snapshot lock' "$T/out" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 3 ]] && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 clone held by a lock: reported, destroy not run" || bad "#145 held (rc=$RC)"
# teardown fails (FunctionError): FAILED, destroy not run
reset "$(jq -c --arg i "$DI" '.teardown_fails=[$i]' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a2) teardown of the drill.*ONTAP unreachable' "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 teardown fails: FAILED with the reason, destroy not run" || bad "#145 teardown fails (rc=$RC)"
# FSx cannot be read: FAILED, destroy still attempted (as before)
reset "$(jq -c '.fsx_describe_err="AccessDenied"' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a2) drill clones: fsx describe-volumes' "$T/out" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 FSx unreadable: a2 FAILED, destroy still attempted" || bad "#145 fsx unreadable (rc=$RC)"
# #125: two file systems on one Lambda; the drill's clones on both are torn down by one teardown (the Lambda fans
# out) and its answer is per backend
DN2=drl_0eeeeeeeeeeeeeeee_app02_data DV2=fsvol-0ddddddddddddddd2
DRILL2() { jq -c --arg v "$DV" --arg n "$DN" --arg v2 "$DV2" --arg n2 "$DN2" '.drill_clones=[[$v,$n,"vu-d"],[$v2,$n2,"vu-e"]]
  | .vol_fs={($v2):"fs-0bbbbbbbbbbbbbbbb"} | .multi_backend=true | .clone_backend={($n2):"secondary"}' <<<"$(EXTRA_STATE)"; }
reset "$(DRILL2)"; EXTRA_ENV="$TWO_FS LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '"action":"teardown"' "$LOG") -eq 1 ]] && grep -q "$TD" "$LOG" \
  && grep -q "^ok: a2) teardown of the drill of $DI.*secondary: volume:$DN2" "$T/out" \
  && ok "two file systems: one teardown for the drill, removed clones named per backend" || bad "two fs teardown (rc=$RC)"
reset "$(jq -c --arg i "$DI" '.drill_held=[$i] | .held_backends=["secondary"]' <<<"$(DRILL2)")"; EXTRA_ENV="$TWO_FS LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "^skipped: a2) teardown of the drill of $DI.*held by a snapshot lock (secondary: $DN2: a locked snapshot)" "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "two file systems, clone held on secondary: drill kept, backend named, destroy not run" || bad "two fs held (rc=$RC)"
# --- #253: FSx keeps listing a clone ONTAP already deleted (20+ min). After LAB_DOWN_STALE_AFTER polls, a torn-down
# drill's clone that ONTAP no longer has is deleted through FSx; anything else is only waited for.
STALEQ="lambda invoke.*\"action\":\"ontap_get\".*\"name\":\"$DN\""
reset "$(jq -c '.drill_lag=100 | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=6" run lab-down.sh --yes
q=$(line_of "$STALEQ"); d=$(line_of "^fsx delete-volume --volume-id $DV --ontap-configuration SkipFinalBackup=true")
[[ $RC -eq 0 && -n "$q" && -n "$d" ]] && (( q < d )) && grep -q "^ok: a2) $DN ($DV): ONTAP no longer has it" "$T/out" \
  && grep -q '^ok: a2) the drill clones are gone' "$T/out" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "#253 stale FSx listing of a deleted clone: checked on ONTAP, deleted through FSx, destroy runs" \
  || bad "#253 stale clone (rc=$RC q=$q d=$d)"
reset "$(jq -c --arg n "$DN" '.drill_lag=100 | .drill_stale=true | .ontap_keeps=[$n]' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && grep -q "^FAILED: a2) drill clone volumes still present: $DN ($DV)" "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#253 ONTAP still has the clone: not deleted through FSx, waited for, destroy not run" || bad "#253 ontap keeps (rc=$RC)"
reset "$(jq -c '.drill_lag=100 | .drill_stale=true | .clone_query_fails=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" && grep -q "a2) $DN ($DV): ONTAP not readable" "$T/out" \
  && grep -q "^FAILED: a2) drill clone volumes still present: $DN" "$T/out" \
  && ok "#253 ONTAP unreadable: nothing deleted through FSx" || bad "#253 ontap unreadable (rc=$RC)"
reset "$(jq -c '.drill_lag=100 | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=2" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && ok "#253 before LAB_DOWN_STALE_AFTER polls: ONTAP not asked, nothing deleted" || bad "#253 early (rc=$RC)"
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"running"} | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=6" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && ok "#253 a running drill's clone is never checked or deleted" || bad "#253 running drill (rc=$RC)"
# no drill: no teardown call, one ok line, the rest unchanged
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '"action":"teardown"' "$LOG" && grep -q '^ok: a2) no drill clones' "$T/out" \
  && ok "#145 no drill: no teardown call" || bad "#145 no drill (rc=$RC)"
# before destroy the non-root volumes are named (the SVM root is not)
reset "$(jq -c '.with_root=true' <<<"$FULL")"; run lab-down.sh --yes
n=$(grep -n -m1 '^f) non-root volumes in the lab file systems:' "$T/out" | cut -d: -f1); o=$(grep -n -m1 '^ok: f) terraform destroy' "$T/out" | cut -d: -f1)
[[ -n "$n" && -n "$o" ]] && (( n < o )) && grep -q '^f) non-root volumes.*app01_data (fsvol-0aaaaaaaaaaaaaaa1)' "$T/out" \
  && ! grep -q '^f) non-root volumes.*svm_cfg_root' "$T/out" && ok "#145 non-root volumes named before destroy, root left out" || bad "#145 volume note (n=$n o=$o)"
# destroy rejected for non-root volumes: wait for the drill clones, name the volumes, retry once
reset "$FULL"; : >"$T/failonce"
EXTRA_ENV="FAKE_TF_FAIL_ONCE=$T/failonce FAKE_TF_FAIL_MSG=Cannot_delete_storage_virtual_machine_while_it_has_non-root_volumes" run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '^terraform .*destroy' "$LOG") -eq 2 ]] && grep -q 'SVM still has non-root volumes' "$T/out" \
  && [[ $(grep -c '^f) non-root volumes in the lab file systems' "$T/out") -eq 2 ]] && grep -q '^ok: f) terraform destroy (after retry)' "$T/out" \
  && ok "#145 destroy rejected for non-root volumes: waited, named, retried once" || bad "#145 non-root retry (rc=$RC)"
# --- #126: a drill still launching while the teardown runs ---
JOB='[{"jobID":"drsjob-9","status":"STARTED","participatingServers":[{"sourceServerID":"s-0123456789abcdef0"}]}]'
reset "$(jq -c --argjson j "$JOB" '.jobs=$j | .job_polls=2' <<<"$FULL")"; run lab-down.sh --yes
w=$(grep -n '^drs describe-jobs' "$LOG" | tail -1 | cut -d: -f1); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$w" && -n "$t" ]] && (( w < t )) && [[ $(grep -c '^drs describe-jobs' "$LOG") -eq 3 ]] && grep -q 'waiting.*drsjob-9' "$T/out" \
  && ok "#126 a running DRS job is waited out before step a" || bad "#126 job wait (rc=$RC w=$w t=$t)"

reset "$(jq -c --argjson j "$JOB" '.jobs=$j' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_JOB_POLLS=3" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a).*drsjob-9' "$T/out" && ! grep -qE '^drs (terminate|disconnect|delete)' "$LOG" \
  && ok "#126 a job that does not finish is named and its server left alone" || bad "#126 stuck job (rc=$RC)"

reset "$(jq -c --argjson j "$JOB" '.jobs=($j | .[0].participatingServers[0].sourceServerID="s-0eeeeeeeeeeeeeeee")' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '^drs describe-jobs' "$LOG") -eq 1 ]] && ok "#126 another server's job is ignored" || bad "#126 other job (rc=$RC)"

reset "$(jq -c '.recovery_instances=[] | .late_instances=["i-0eeeeeeeeeeeeeeee"] | .delete_conflicts=1' <<<"$FULL")"; run lab-down.sh --yes
t=$(line_of '^drs terminate-recovery-instances'); x=$(grep -n '^drs delete-source-server' "$LOG" | tail -1 | cut -d: -f1)
[[ $RC -eq 0 && -n "$t" && -n "$x" ]] && (( t < x )) && [[ $(grep -c '^drs delete-source-server' "$LOG") -eq 2 ]] \
  && ok "#126 an instance that appears late: terminated, then the delete is retried" || bad "#126 late instance (rc=$RC t=$t x=$x)"

DEP='An error occurred (DependencyViolation) when calling DeleteSecurityGroup: has a dependent object'
reset "$(jq -c --arg e "$DEP" '.delete_conflicts=99 | .errors={"ec2 delete-security-group":$e}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_CONFLICT_RETRIES=2 LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: b)' "$T/out" && [[ $(grep -c '^drs delete-source-server' "$LOG") -eq 3 ]] \
  && [[ $(grep -c '^ec2 delete-security-group --group-id sg-0222222222222222' "$LOG") -le 2 ]] && grep -q 'source server is still' "$T/out" \
  && ok "#126 a server that stays: bounded retries, and step e does not poll" || bad "#126 stuck server (rc=$RC)"

# --- #112: what the deployment tagged is found by its tag, also when the source server IDs are lost ---
# an interrupted teardown: the DRS server is gone, its tagged snapshot and volume stayed; another server's stays
reset "$(jq -c '.agent=false | .recovery_instances=[] | .live_sids=["s-0bbbbbbbbbbbbbbbb"]
  | .tagged_snapshots=[["snap-0aaaaaaaaaaaaaaaa","s-0123456789abcdef0"],["snap-0bbbbbbbbbbbbbbbb","s-0bbbbbbbbbbbbbbbb"]]
  | .tagged_volumes=["vol-0aaaaaaaaaaaaaaaa"] | .volumes=[["vol-0aaaaaaaaaaaaaaaa",8,"available"]]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^ec2 describe-snapshots --owner-ids self --filters Name=tag:drs-fsxn:deployment,Values=drs-fsxn' "$LOG" \
  && grep -q '^ec2 delete-snapshot --snapshot-id snap-0aaaaaaaaaaaaaaaa' "$LOG" && ! grep -q 'delete-snapshot --snapshot-id snap-0bbbbbbbbbbbbbbbb' "$LOG" \
  && grep -q '^ec2 delete-volume --volume-id vol-0aaaaaaaaaaaaaaaa' "$LOG" \
  && ok "#112 tagged leftovers of a gone source server are deleted without a flag; a live server's snapshot stays" \
  || bad "#112 tagged leftovers (rc=$RC)"
# nothing tagged: nothing deleted
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -qE "$DELETES" "$LOG" && grep -q '^skipped: h2)' "$T/out" && ok "#112 nothing tagged: nothing deleted" || bad "#112 nothing tagged (rc=$RC)"
# the server list cannot be read: no snapshot is deleted
reset "$(jq -c '.agent=false | .recovery_instances=[] | .tagged_snapshots=[["snap-0aaaaaaaaaaaaaaaa","s-0123456789abcdef0"]]
  | .errors={"drs describe-source-servers":"AccessDeniedException) not authorized"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q '^ec2 delete-snapshot' "$LOG" && grep -q '^FAILED: h2)' "$T/out" \
  && ok "#112 servers unreadable: tagged snapshots are kept" || bad "#112 unreadable servers (rc=$RC)"

# --- after a failback DRS knows the server by the instance it was failed back to ---
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeeee" | .tag="APP01"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" \
  && grep -q '^drs delete-source-server --source-server-id s-0123456789abcdef0' "$LOG" && grep -q 'is the one for APP01' "$T/out" \
  && ok "failback: the server is found by host name when its instance is tagged for the host" || bad "failback lookup (rc=$RC)"
# #376: the instance DRS launched at the failback is terminated, after the server is deleted
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeeee" | .tag="APP01" | .instance_states={"i-0eeeeeeeeeeeeeeee":"stopped"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^ec2 terminate-instances --instance-ids i-0eeeeeeeeeeeeeeee' "$LOG" \
  && [[ "$(grep -E '^drs delete-source-server|^ec2 terminate-instances' "$LOG" | cut -d' ' -f1,2 | paste -sd,)" == "drs delete-source-server,ec2 terminate-instances" ]] \
  && ok "#376 failback: the launched instance is terminated after the server is deleted" || bad "#376 terminate (rc=$RC)"
# not tagged for the host: nothing is terminated either
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeee"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 terminate-instances' "$LOG" && ok "#376 a same-named server not tagged for the host is not terminated" || bad "#376 untagged terminate (rc=$RC)"
# not tagged for the host: another deployment's server of that name is left alone
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeee"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -qE '^drs (disconnect|delete)-source-server' "$LOG" && grep -q 'left alone' "$T/out" \
  && ok "failback: a same-named server whose instance is not tagged for the host is left alone" || bad "untagged same name (rc=$RC)"

finish
