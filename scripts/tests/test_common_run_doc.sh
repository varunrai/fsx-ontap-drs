#!/usr/bin/env bash
# run_doc (#283): succeeds only when the SSM command reached Success. A command still running when the wait ends, and
# a send-command that fails (also inside $(...), where errexit does not stop it), return 1 instead of output.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"
# Stub aws: SEND=fail makes send-command fail, SEND=empty returns no id; STATUS is every invocation's status.
cat >"$T/bin/aws" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
case "$1 $2" in
  "ssm send-command")
    [[ "${SEND:-}" == fail ]] && { echo "An error occurred (InvalidInstanceId)" >&2; exit 254; }
    [[ "${SEND:-}" == empty ]] && { echo None; exit 0; }
    echo cmd-1 ;;
  "ssm get-command-invocation")
    case "$*" in
      *"--query Status"*) echo "${STATUS:-Success}" ;;
      *) echo "partial output" ;;
    esac ;;
esac
exit 0
STUB
chmod +x "$T/bin/aws"
LOG="$T/calls.log" IID=i-0123456789abcdef0
fail=0
call() { # call [VAR=value...] -> output in $OUT, status in $RC; run_doc inside $(...) as the scripts call it
  : >"$LOG"
  OUT="$(env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" REGION=us-east-1 TF_DIR="$T/none" STUB_LOG="$LOG" RUN_DOC_POLLS=3 \
    RUN_DOC_SLEEP=0 "$@" bash -c ". '$ROOT/scripts/common.sh'; out=\"\$(run_ps $IID 'hostname')\" || exit 7; echo \"OUT=\$out\"" 2>&1)"
  RC=$?
}
check() { # check <label> <condition...>
  local label="$1"; shift
  if "$@"; then echo "PASS $label"; else echo "FAIL $label (rc=$RC)"; sed 's/^/    | /' <<<"$OUT" | tail -n 6; fail=1; fi
}
polls() { grep -c -- '--query Status' "$LOG"; }

call
check "Success: the output is returned" eval '[[ $RC -eq 0 ]] && grep -q "OUT=partial output" <<<"$OUT"'
call STATUS=InProgress
check "still InProgress when the wait ends: returns 1 and says so" \
  eval '[[ $RC -eq 7 && $(polls) -eq 3 ]] && grep -q "did not finish: still InProgress" <<<"$OUT"'
call STATUS=Failed
check "Failed: returns 1" eval '[[ $RC -eq 7 ]] && grep -q "ERROR: AWS-RunPowerShellScript Failed" <<<"$OUT"'
call SEND=fail
check "send-command fails: returns 1 at once, no polling" \
  eval '[[ $RC -eq 7 && $(polls) -eq 0 ]] && grep -q "send-command to $IID failed" <<<"$OUT"'
call SEND=empty
check "send-command returns no id: returns 1, no polling" \
  eval '[[ $RC -eq 7 && $(polls) -eq 0 ]] && grep -q "returned no command id" <<<"$OUT"'
exit $fail
