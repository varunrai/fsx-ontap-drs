#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
# Teardown order, reruns and error handling. The other parts are in the other test_lab_down*.sh files; fixtures are in lab_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"

reset "$FULL"; run lab-down.sh --help
[[ $RC -eq 0 && ! -s "$LOG" ]] && grep -q Usage "$T/out" && ok "--help rc 0" || bad "--help (rc=$RC)"
reset "$FULL"; run lab-down.sh --bogus
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "unknown flag rc 2" || bad "unknown flag (rc=$RC)"

reset "$FULL"; run lab-down.sh --dry-run; r1=$RC; cp "$T/out" "$T/out1"
run lab-down.sh --dry-run
[[ $r1 -eq 0 && $RC -eq 0 && ! -s "$LOG" ]] && cmp -s "$T/out" "$T/out1" && grep -q 'g) list' "$T/out" \
  && ok "--dry-run twice: rc 0, identical output, no aws/terraform calls" || bad "--dry-run (rc=$r1/$RC, calls=$(wc -l <"$LOG"))"
EXTRA_ENV="REGION=eu-west-1 DRS_FSXN_PREFIX=/p" run lab-down.sh --dry-run
grep -q 'eu-west-1' "$T/out" && grep -q '/p' "$T/out" && [[ ! -s "$LOG" ]] && ok "--dry-run shows resolved region/prefix" || bad "dry-run names"

reset "$FULL"; run lab-down.sh
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "no --yes: rc 2, no calls at all" || bad "no --yes (rc=$RC)"

reset "$FULL"; run lab-down.sh --yes
t=$(line_of '^drs terminate-recovery-instances'); d=$(line_of '^drs disconnect-source-server'); x=$(line_of '^drs delete-source-server')
c=$(line_of '^lambda invoke.*lab_cleanup'); s=$(line_of '^ssm delete-parameters'); g=$(line_of '^ec2 delete-security-group'); f=$(line_of '^terraform .*destroy'); l=$(line_of '^ec2 describe-volumes')
if [[ $RC -eq 0 && -n "$t$d$x$c$s$g$f$l" ]] && (( t < d && d < x && x < c && c < s && s < g && g < f && f < l )); then
  ok "full teardown order a($t) b($d,$x) c($c) d($s) e($g) f($f) g($l)"
else bad "full order (rc=$RC t=$t d=$d x=$x c=$c s=$s g=$g f=$f l=$l)"; fi
# #328: a failed lab_cleanup is FAILED by its exit status, with the Lambda's message
reset "$(jq -c '.lab_cleanup_error = "consistency group busy"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -ne 0 ]] && grep -q '^FAILED: c) lab_cleanup.*consistency group busy' "$T/out" \
  && ok "failed lab_cleanup: FAILED with the Lambda's message" || bad "failed lab_cleanup (rc=$RC)"
reset "$FULL"; run lab-down.sh --yes
grep -q 'lab_cleanup.*cg_app01' "$LOG" && grep -q 'terminate-recovery-instances --recovery-instance-ids i-0eeeeeeeeeeeeeee' "$LOG" \
  && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" && ok "lab_cleanup payload and scoped ids" || bad "scoping"
[[ $(grep -c '^ec2 delete-security-group' "$LOG") -eq 2 ]] && grep -q 'sg-0222222222222222' "$LOG" && grep -q 'sg-0333333333333333' "$LOG" \
  && ! grep -q 'sg-0111111111111111' "$LOG" && ok "only the DRS Replication/Conversion SGs deleted" || bad "SG scoping"
grep -q 'delete-parameters --names /drs-fsxn/host/APP01' "$LOG" && grep -q 'delete-parameters --names /drs-fsxn/disks/APP01' "$LOG" \
  && grep -q 'delete-parameters --names /drs-fsxn/onboarding/APP01' "$LOG" \
  && ok "SSM deletes only under <prefix>/host, /disks and /onboarding" || bad "ssm scoping"
! grep -qE "$DELETES" "$LOG" && grep -q 'vol-0aaaaaaaaaaaaaaaa' "$T/out" && grep -q 'snap-0aaaaaaaaaaaaaaaa' "$T/out" && grep -q manually "$T/out" \
  && ok "leftover volumes/snapshots listed, never deleted" || bad "leftovers"
grep -q '^ok: ' "$T/out" && ok "ok: lines present" || bad "ok lines"

# second run after full teardown (terraform state now empty)
: >"$LOG"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'already gone' "$T/out" && grep -q '^skipped:' "$T/out" && ! grep -qE '^drs (terminate|disconnect|delete)|^terraform .*destroy|^lambda invoke|delete-parameters' "$LOG" \
  && ok "second run: rc 0, already gone, no mutating calls" || bad "second run (rc=$RC)"

# CONFIRM=yes works
reset "$FULL"; EXTRA_ENV="CONFIRM=yes" run lab-down.sh
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && ok "CONFIRM=yes accepted" || bad "CONFIRM=yes (rc=$RC)"

# partial lab-up: infra exists, no Lambda, no DRS server, no params/SGs
reset "$(jq -c '.agent=false | .no_lambda=true | .recovery_instances=[] | .params={} | .sgs=[]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^skipped: c)' "$T/out" && grep -q '^skipped: a)' "$T/out" && grep -q '^skipped: b)' "$T/out" \
  && ! grep -q '^lambda invoke' "$LOG" && grep -q '^terraform .*destroy' "$LOG" && ! grep -qE "$DELETES" "$LOG" \
  && grep -q '^skipped: 0) lock check' "$T/out" \
  && ok "partial lab: rc 0 with skipped lines (lock check too), destroy still runs" || bad "partial lab (rc=$RC)"

# already-disconnected server is only deleted
reset "$(jq -c '.server_disconnected=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^drs disconnect-source-server' "$LOG" && grep -q '^drs delete-source-server' "$LOG" \
  && ok "disconnected server: delete only" || bad "disconnected (rc=$RC)"

# --- fix round 1: errors are not "not found" ---
# (a) invalid credentials: rc 1, nothing mutated
reset "$(jq -c '.errors={"sts get-caller-identity":"ExpiredToken) when calling the GetCallerIdentity operation: token expired"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -qi 'credentials' "$T/out" && ! grep -qE '^(drs (terminate|disconnect|delete)|lambda invoke|ssm delete|ec2 delete|terraform .*destroy)' "$LOG" \
  && ! grep -q 'already gone' "$T/out" && ok "invalid credentials: rc 1, no mutating call" || bad "credentials (rc=$RC)"

# (b) AccessDenied on delete-source-server: FAILED, later steps still attempted, rc 1
reset "$(jq -c '.errors={"drs delete-source-server":"AccessDeniedException) when calling DeleteSourceServer: not authorized"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: b)' "$T/out" && grep -q 'AccessDenied' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && grep -q '^lambda invoke' "$LOG" && grep -q '^ssm delete-parameters' "$LOG" && grep -q '^ec2 delete-security-group' "$LOG" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "AccessDenied on step b: FAILED, c..f still attempted, rc 1" || bad "accessdenied (rc=$RC)"
# ... and the rerun must not claim "already gone" while a failure stands
reset "$(jq -c '.errors={"drs describe-source-servers":"AccessDeniedException) when calling DescribeSourceServers"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED:' "$T/out" && ! grep -q 'already gone' "$T/out" && ok "lookup AccessDenied: rc 1" || bad "lookup denied (rc=$RC)"

# (c) genuine NotFound on each tolerant step: rc 0, skipped
nf() { # name key message
  reset "$(jq -c --arg k "$2" --arg m "$3" '.errors={($k):$m}' <<<"$FULL")"; run lab-down.sh --yes
  [[ $RC -eq 0 ]] && grep -q '^skipped:' "$T/out" && ! grep -q '^FAILED' "$T/out" && ok "NotFound on $1: rc 0" || bad "NotFound $1 (rc=$RC)"
}
nf "terminate" "drs terminate-recovery-instances" "ResourceNotFoundException) recovery instance does not exist"
nf "disconnect" "drs disconnect-source-server" "ResourceNotFoundException) source server not found"
nf "delete-source-server" "drs delete-source-server" "ResourceNotFoundException) source server not found"
nf "get-function" "lambda get-function" "ResourceNotFoundException) Function not found"
nf "delete-parameters" "ssm delete-parameters" "ParameterNotFound) parameter not found"
nf "delete-security-group" "ec2 delete-security-group" "InvalidGroup.NotFound) group does not exist"

# #226: the saved post-launch action id (configure-drs.sh) of each deleted source server is removed, no other file
actions() { rm -f "$T/actions"/.launch-action-id-*; : >"${AID}s-0123456789abcdef0"; : >"${AID}s-0cccccccccccccccc"; }
actions; reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 && ! -e "${AID}s-0123456789abcdef0" && -e "${AID}s-0cccccccccccccccc" ]] \
  && grep -q '^ok: b) removed the saved launch action id .*s-0123456789abcdef0' "$T/out" \
  && ok "#226: the deleted server's launch action id file is removed, another server's is kept" || bad "#226 action id (rc=$RC)"
actions; reset "$(jq -c '.errors={"drs delete-source-server":"ResourceNotFoundException) source server not found"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 0 && ! -e "${AID}s-0123456789abcdef0" ]] && ok "#226: server already gone: its action id file is removed" \
  || bad "#226 not found (rc=$RC)"
actions; reset "$(jq -c '.errors={"drs delete-source-server":"AccessDeniedException) not authorized"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 1 && -e "${AID}s-0123456789abcdef0" ]] && ok "#226: delete-source-server failed: the action id file is kept" \
  || bad "#226 delete failed (rc=$RC)"
rm -f "$T/actions"/.launch-action-id-*; reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q 'launch action id' "$T/out" && ok "#226: no saved file: nothing reported" || bad "#226 no file"

# (d) terraform state list fails for another reason: rc 1, never "already destroyed"
reset "$FULL"; EXTRA_ENV="FAKE_TF_STATE_ERR=Error:_backend_initialization_required" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: terraform state list' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" && ok "state list failure: rc 1" || bad "state list (rc=$RC)"
grep -q '^terraform .*init' "$LOG" && ok "init runs when .terraform is missing" || bad "init"

# (e) DependencyViolation on SG delete: retry later, rc 0
reset "$(jq -c '.errors={"ec2 delete-security-group":"DependencyViolation) resource sg has a dependent object"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^retry later:' "$T/out" && ! grep -q '^FAILED' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && ok "DependencyViolation: retry later, rc 0" || bad "dependency (rc=$RC)"
finish
