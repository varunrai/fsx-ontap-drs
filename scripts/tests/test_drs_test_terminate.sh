#!/usr/bin/env bash
# drs-test.sh terminate (#221): once the drill resources are gone, removing the leftover DRS recovery-instance record
# is best effort. A failed disconnect or delete is logged and the script still ends with exit 0.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
# Stub aws: logs every call; the drill resources are already gone and the instance is TERMINATED.
# FAIL=<subcommand> makes that subcommand fail.
cat >"$T/bin/aws" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
[[ "$2" == "${FAIL:-none}" ]] && { echo "An error occurred (ValidationException)" >&2; exit 254; }
case "$1 $2" in
  "lambda invoke") printf '{"drillVolumes":[]}' >"${@: -1}"; echo '{"StatusCode":200}' ;;
  "drs describe-recovery-instances")
    case "$*" in
      *isDrill*) [[ "${RI_KIND:-drill}" == drill ]] && printf 'True\ts-0aaaaaaaaaaaaaaaa\n'
                 [[ "${RI_KIND:-drill}" == recovery ]] && printf 'False\ts-0aaaaaaaaaaaaaaaa\n'
                 [[ "${RI_KIND:-drill}" == none ]] && echo "None" ;;
      *) echo TERMINATED ;;
    esac ;;
esac
exit 0
STUB
printf '#!/bin/sh\nexit 0\n' >"$T/bin/sleep"
chmod +x "$T/bin/aws" "$T/bin/sleep"
LOG="$T/calls.log" RI=i-0aaaaaaaaaaaaaaaa
fail=0
run() { # run [FAIL=<subcommand>] -> $T/out, $RC
  : >"$LOG"
  timeout 30 env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/none" STUB_LOG="$LOG" REGION=us-east-1 \
    DRS_FSXN_FN=drs-fsxn-orchestrator DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=i-0123456789abcdef0 "$@" \
    bash "$ROOT/scripts/drs-test.sh" terminate "$RI" >"$T/out" 2>&1
  RC=$?
}
check() { # check <label> <condition...>
  local label="$1"; shift
  if "$@"; then echo "PASS $label"; else echo "FAIL $label (rc=$RC)"; sed 's/^/    | /' "$T/out" | tail -n 8; fail=1; fi
}
called() { grep -q -- "$1" "$LOG"; }
said() { grep -q -- "$1" "$T/out"; }

run
check "record removed: disconnect and delete called, exit 0" \
  eval '[[ $RC -eq 0 ]] && called "drs disconnect-recovery-instance" && called "drs delete-recovery-instance" \
    && said "recovery-instance record deleted" && said "drill resources removed"'

run FAIL=disconnect-recovery-instance
check "failed disconnect: logged, delete still tried, exit 0" \
  eval '[[ $RC -eq 0 ]] && said "could not disconnect the recovery-instance record $RI" \
    && called "drs delete-recovery-instance" && said "drill resources removed"'

run FAIL=delete-recovery-instance
check "failed delete: logged with the command to run later, exit 0" \
  eval '[[ $RC -eq 0 ]] && said "could not delete the recovery-instance record $RI" \
    && said "aws drs delete-recovery-instance --recovery-instance-id $RI" && said "drill resources removed" \
    && ! said "recovery-instance record deleted"'
# #321: an instance from a real recovery may serve production: it needs CONFIRM=yes
run RI_KIND=recovery
check "recovery instance without CONFIRM=yes: refused, nothing terminated" \
  eval '[[ $RC -ne 0 ]] && said "real recovery of source server s-0aaaaaaaaaaaaaaaa" && said "CONFIRM=yes" \
    && ! called "drs terminate-recovery-instances"'
run RI_KIND=recovery CONFIRM=yes
check "recovery instance with CONFIRM=yes: terminated" \
  eval '[[ $RC -eq 0 ]] && called "drs terminate-recovery-instances"'
run RI_KIND=none
check "not a DRS recovery instance: refused, nothing terminated" \
  eval '[[ $RC -ne 0 ]] && said "not a DRS recovery instance" && ! called "drs terminate-recovery-instances"'
run FAIL=describe-recovery-instances
check "lookup fails: refused, nothing terminated" \
  eval '[[ $RC -ne 0 ]] && said "could not look up" && ! called "drs terminate-recovery-instances"'
exit $fail
