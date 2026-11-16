#!/usr/bin/env bash
# Hermetic tests for scripts/lab-up.sh (fake terraform; bootstrap/onboard replaced by recorders).
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
for n in bootstrap onboard; do
  printf '#!/usr/bin/env bash\necho "%s $*" >>"$FAKE_AWS_LOG"\n' "$n" >"$T/$n.sh"; chmod +x "$T/$n.sh"
done
export_env="DRS_FSXN_LAB_BOOTSTRAP=$T/bootstrap.sh DRS_FSXN_ONBOARD=$T/onboard.sh"

reset "$FULL" down; run lab-up.sh --help
[[ $RC -eq 0 && ! -s "$LOG" ]] && grep -q Usage "$T/out" && ok "--help rc 0" || bad "--help (rc=$RC)"
reset "$FULL" down; run lab-up.sh --bogus
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "unknown flag rc 2" || bad "unknown flag (rc=$RC)"

reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --dry-run; r1=$RC; cp "$T/out" "$T/out1"
EXTRA_ENV="$export_env" run lab-up.sh --dry-run
[[ $r1 -eq 0 && $RC -eq 0 && ! -s "$LOG" ]] && cmp -s "$T/out" "$T/out1" && grep -q 'terraform apply' "$T/out" \
  && ok "--dry-run twice: rc 0, identical, no calls" || bad "--dry-run (rc=$r1/$RC calls=$(wc -l <"$LOG"))"

reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --yes
i=$(line_of '^terraform .*init'); a=$(line_of '^terraform .*apply'); b=$(line_of '^bootstrap'); o=$(line_of '^onboard')
if [[ $RC -eq 0 ]] && [[ -n "$i$a$b$o" ]] && (( i < a && a < b && b < o )); then ok "stage order init($i) apply($a) bootstrap($b) onboard($o)"
else bad "order (rc=$RC i=$i a=$a b=$b o=$o)"; fi
grep -q 'apply -auto-approve' "$LOG" && ok "--yes passes -auto-approve" || bad "auto-approve"
grep -q '^onboard --instance-id i-0123456789abcdef0 --hostname APP01 --iqn iqn.1991-05.com.microsoft:app01 --cg cg_app01' "$LOG" \
  && ok "onboard args from lab outputs" || bad "onboard args"

reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh
grep -q '^terraform .*apply$' "$LOG" && ! grep -q auto-approve "$LOG" && ok "without --yes terraform asks itself" || bad "no-yes apply"

# rerun after success: same stages, rc 0 (stages are idempotent by themselves)
: >"$LOG"; EXTRA_ENV="$export_env" run lab-up.sh --yes
[[ $RC -eq 0 ]] && grep -q '^onboard' "$LOG" && ok "rerun rc 0" || bad "rerun (rc=$RC)"

# failing bootstrap stops before onboard
printf '#!/usr/bin/env bash\nexit 1\n' >"$T/bootstrap.sh"
reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --yes
[[ $RC -ne 0 ]] && ! grep -q '^onboard' "$LOG" && ok "bootstrap failure aborts before onboard" || bad "bootstrap fail (rc=$RC)"
exit $fail
