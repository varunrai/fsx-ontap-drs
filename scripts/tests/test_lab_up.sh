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
grep -q '^onboard --instance-id i-0123456789abcdef0 --hostname APP01 --iqn iqn.1991-05.com.microsoft:app01 --region' "$LOG" \
  && ok "onboard args from lab outputs" || bad "onboard args"
grep -q -- '--ladder 5min:12:1' "$LOG" && ok "lab onboard uses the short lab ladder (#180)" || bad "lab ladder"

reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh
grep -q '^terraform .*apply$' "$LOG" && ! grep -q auto-approve "$LOG" && ok "without --yes terraform asks itself" || bad "no-yes apply"

# rerun after success: same stages, rc 0 (stages are idempotent by themselves)
: >"$LOG"; EXTRA_ENV="$export_env" run lab-up.sh --yes
[[ $RC -eq 0 ]] && grep -q '^onboard' "$LOG" && ok "rerun rc 0" || bad "rerun (rc=$RC)"

# two lab sources: both bootstrapped, only the primary onboarded, the onboard command printed for the other
TWO="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"i-0aaaaaaaaaaaaaaaa\"}"
reset "$FULL" down; EXTRA_ENV="$export_env $TWO" run lab-up.sh --yes
if [[ $RC -eq 0 ]] && grep -q '^bootstrap --host APP01$' "$LOG" && grep -q '^bootstrap --host APP02$' "$LOG" \
   && [[ $(grep -c '^onboard' "$LOG") -eq 1 ]] && grep -q '^onboard --instance-id i-0123456789abcdef0 --hostname APP01' "$LOG" \
   && grep -q 'scripts/onboard.sh --instance-id i-0aaaaaaaaaaaaaaaa --hostname APP02 --iqn iqn.1991-05.com.microsoft:app02 --region' "$T/out"
then ok "two sources: both bootstrapped, APP01 onboarded, APP02 left with its onboard command"
else bad "two sources (rc=$RC)"; fi
reset "$FULL" down; EXTRA_ENV="$export_env $TWO" run lab-up.sh --yes --onboard-all
[[ $RC -eq 0 && $(grep -c '^onboard' "$LOG") -eq 2 ]] && grep -q '^onboard --instance-id i-0aaaaaaaaaaaaaaaa --hostname APP02 --iqn iqn.1991-05.com.microsoft:app02 --region' "$LOG" \
  && ok "--onboard-all onboards every source" || bad "--onboard-all (rc=$RC)"
b2=$(line_of '^bootstrap --host APP02'); o1=$(line_of '^onboard'); (( b2 < o1 )) && ok "every bootstrap finishes before the first onboard" || bad "bootstrap/onboard order b2=$b2 o1=$o1"
# one failing host's bootstrap stops before any onboard
printf '#!/usr/bin/env bash\necho "bootstrap $*" >>"$FAKE_AWS_LOG"\n[[ "$*" == *APP02* ]] && exit 1; exit 0\n' >"$T/bootstrap.sh"
reset "$FULL" down; EXTRA_ENV="$export_env $TWO" run lab-up.sh --yes
[[ $RC -ne 0 ]] && ! grep -q '^onboard' "$LOG" && ok "one host's bootstrap failure aborts before onboard" || bad "one host bootstrap fail (rc=$RC)"
printf '#!/usr/bin/env bash\necho "bootstrap $*" >>"$FAKE_AWS_LOG"\n' >"$T/bootstrap.sh"

# three sources on two file systems: APP03 is onboarded with its file system's registry name (#125)
THREE="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"i-0aaaaaaaaaaaaaaaa\",\"APP03\":\"i-0bbbbbbbbbbbbbbbb\"}"
HB='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa","iscsi_ips":["10.0.0.1"],"post_launch_document":"drs-fsxn-PostLaunchTrigger","isolated_security_group_id":"sg-0111111111111111","recovery_instance_profile":"drs-fsxn-recovery"},"APP02":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa","iscsi_ips":["10.0.0.1"],"post_launch_document":"drs-fsxn-PostLaunchTrigger","isolated_security_group_id":"sg-0111111111111111","recovery_instance_profile":"drs-fsxn-recovery"},"APP03":{"backend":"secondary","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn-secondary","fsx_file_system_id":"fs-0bbbbbbbbbbbbbbbb","iscsi_ips":["10.0.1.1"],"post_launch_document":"drs-fsxn-PostLaunchTrigger","isolated_security_group_id":"sg-0111111111111111","recovery_instance_profile":"drs-fsxn-recovery"}}'
reset "$FULL" down; EXTRA_ENV="$export_env $THREE FAKE_TF_HOST_BACKENDS=$HB" run lab-up.sh --yes --onboard-all
if [[ $RC -eq 0 ]] && grep -q '^onboard --instance-id i-0bbbbbbbbbbbbbbbb --hostname APP03 .*--backend secondary --fsx-id fs-0bbbbbbbbbbbbbbbb' "$LOG" \
   && grep -q '^onboard --instance-id i-0aaaaaaaaaaaaaaaa --hostname APP02 .*--backend default --fsx-id fs-0aaaaaaaaaaaaaaaa' "$LOG" \
   && ! grep -qE '^onboard .*--(function-name|param-prefix)' "$LOG"
then ok "second file system: APP03 onboarded with --backend secondary, APP02 with default; one Lambda, deployment prefix"
else bad "several file systems (rc=$RC)"; fi

# --boot-login passes --boot-login --verify-reboot to onboard (#153)
reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --yes --boot-login
[[ $RC -eq 0 ]] && grep -q '^onboard --instance-id i-0123456789abcdef0 .*--boot-login --verify-reboot' "$LOG" \
  && ok "--boot-login reaches onboard" || bad "--boot-login (rc=$RC)"
reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --yes
! grep -q -- '--boot-login' "$LOG" && ok "no --boot-login by default" || bad "boot login passed without the flag"

# failing bootstrap stops before onboard
printf '#!/usr/bin/env bash\nexit 1\n' >"$T/bootstrap.sh"
reset "$FULL" down; EXTRA_ENV="$export_env" run lab-up.sh --yes
[[ $RC -ne 0 ]] && ! grep -q '^onboard' "$LOG" && ok "bootstrap failure aborts before onboard" || bad "bootstrap fail (rc=$RC)"
# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
exit $fail
