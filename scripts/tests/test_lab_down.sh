#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
DELETES='delete-volume|delete-snapshot|--force'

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
c=$(line_of '^lambda invoke'); s=$(line_of '^ssm delete-parameters'); g=$(line_of '^ec2 delete-security-group'); f=$(line_of '^terraform .*destroy'); l=$(line_of '^ec2 describe-volumes')
if [[ $RC -eq 0 && -n "$t$d$x$c$s$g$f$l" ]] && (( t < d && d < x && x < c && c < s && s < g && g < f && f < l )); then
  ok "full teardown order a($t) b($d,$x) c($c) d($s) e($g) f($f) g($l)"
else bad "full order (rc=$RC t=$t d=$d x=$x c=$c s=$s g=$g f=$f l=$l)"; fi
grep -q 'lab_cleanup.*cg_app01' "$LOG" && grep -q 'terminate-recovery-instances --recovery-instance-ids i-0eeeeeeeeeeeeeee' "$LOG" \
  && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" && ok "lab_cleanup payload and scoped ids" || bad "scoping"
[[ $(grep -c '^ec2 delete-security-group' "$LOG") -eq 2 ]] && grep -q 'sg-0222222222222222' "$LOG" && grep -q 'sg-0333333333333333' "$LOG" \
  && ! grep -q 'sg-0111111111111111' "$LOG" && ok "only the DRS Replication/Conversion SGs deleted" || bad "SG scoping"
grep -q 'delete-parameters --names /drs-fsxn/host/APP01' "$LOG" && grep -q 'delete-parameters --names /drs-fsxn/disks/APP01' "$LOG" \
  && ok "SSM deletes only under <prefix>/host and /disks" || bad "ssm scoping"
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
  && ok "partial lab: rc 0 with skipped lines, destroy still runs" || bad "partial lab (rc=$RC)"

# already-disconnected server is only deleted
reset "$(jq -c '.server_disconnected=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^drs disconnect-source-server' "$LOG" && grep -q '^drs delete-source-server' "$LOG" \
  && ok "disconnected server: delete only" || bad "disconnected (rc=$RC)"
exit $fail
