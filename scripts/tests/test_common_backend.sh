#!/usr/bin/env bash
# Hermetic test of scripts/common.sh backend selection (#125 phase 3): DEPLOY_PREFIX, BACKEND, resolve_backend
# (reads the registry parameter <deployment prefix>/backends), with_backend and valid_backend_name.
# A fake `aws` (tests/fake_aws.py) and a stub `terraform` sit first on PATH; no AWS access.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/tf"
ln -s "$ROOT/scripts/tests/fake_aws.py" "$T/bin/aws"
cat >"$T/bin/terraform" <<'STUB'
#!/usr/bin/env bash
case "${@: -1}" in
  region) printf us-east-1 ;; orchestrator_function) printf drs-fsxn-orchestrator ;; param_prefix) printf /drs-fsxn ;;
  host_backends) [[ -n "${FAKE_TF_HOST_BACKENDS:-}" ]] || exit 1; printf '%s' "$FAKE_TF_HOST_BACKENDS" ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$T/bin/terraform"
LOG="$T/aws.log" STATE="$T/state.json"
TWO='{"default":{"ontapHost":"198.51.100.10","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:a","svm":"svm1","paramPrefix":"/drs-fsxn","fsxId":"fs-0aaaaaaaaaaaaaaaa"},
 "secondary":{"ontapHost":"198.51.100.20","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:b","svm":"svm2","paramPrefix":"/drs-fsxn-secondary/","fsxId":"fs-0bbbbbbbbbbbbbbbb"}}'
ONE='{"secondary":{"ontapHost":"198.51.100.20","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:b","svm":"svm2","paramPrefix":"/drs-fsxn-secondary","fsxId":"fs-0bbbbbbbbbbbbbbbb"}}'
HB='{"APP03":{"backend":"secondary","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn-secondary"}}'
fail=0
# state <registry JSON or ""> [<registry error>]
state() {
  jq -n --arg r "$1" --arg e "${2:-}" '{record: null}
    + (if $r == "" then {} else {registry: ($r | fromjson)} end) + (if $e == "" then {} else {registry_error: $e} end)' >"$STATE"
  : >"$LOG"
}
# drive <snippet> [VAR=value...]: source common.sh in a clean env and run the snippet; stdout+stderr -> $OUT, rc -> $RC
drive() {
  local snippet="$1"; shift
  OUT="$(env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/tf" FAKE_AWS_LOG="$LOG" FAKE_AWS_STATE="$STATE" "$@" \
    bash -c ". '$ROOT/scripts/common.sh'; $snippet" 2>&1)"
  RC=$?
}
RESOLVE='resolve_backend; echo "RES=$BACKEND|$PREFIX|${FSX_ID:-}"'
expect() { # name want
  if [[ $RC -eq 0 && "$OUT" == *"RES=$2"* ]]; then echo "PASS $1"; else echo "FAIL $1: rc=$RC out=$OUT"; fail=1; fi
}
expect_die() { # name text-in-message
  if [[ $RC -ne 0 && "$OUT" == *"$2"* && "$OUT" != *"RES="* ]]; then echo "PASS $1"; else echo "FAIL $1: rc=$RC out=$OUT"; fail=1; fi
}

state ""
drive "$RESOLVE"; expect "single form, none named" "|/drs-fsxn|"
grep -q 'ssm get-parameter --name /drs-fsxn/backends' "$LOG" && echo "PASS registry read at <deployment prefix>/backends" \
  || { echo "FAIL registry not read at /drs-fsxn/backends: $(cat "$LOG")"; fail=1; }
drive "$RESOLVE" DRS_FSXN_BACKEND=default; expect "single form, default" "|/drs-fsxn|"
drive "$RESOLVE" DRS_FSXN_BACKEND=secondary; expect_die "single form, other name" "does not exist"

state "" "An error occurred (AccessDeniedException) when calling the GetParameter operation"
drive "$RESOLVE"; expect_die "registry unreadable" "ssm:GetParameter"

state "$TWO"
drive "$RESOLVE" DRS_FSXN_BACKEND=secondary; expect "named secondary" "secondary|/drs-fsxn-secondary|fs-0bbbbbbbbbbbbbbbb"
drive "$RESOLVE" DRS_FSXN_BACKEND=nope; expect_die "unknown name" "default, secondary"
drive "$RESOLVE"; expect_die "several, none named" "--backend"
drive "FSX_ID=fs-0bbbbbbbbbbbbbbbb; $RESOLVE"; expect "none named, FSX_ID selects" "secondary|/drs-fsxn-secondary|fs-0bbbbbbbbbbbbbbbb"
drive "FSX_ID=fs-0cccccccccccccccc; $RESOLVE"; expect_die "none named, FSX_ID matches nothing" "--backend"
drive "FSX_ID=fs-0bbbbbbbbbbbbbbbb; $RESOLVE" DRS_FSXN_BACKEND=default; expect_die "named default, FSX_ID conflict" "fs-0bbbbbbbbbbbbbbbb"
drive "$RESOLVE" DRS_FSXN_HOST=APP03 FAKE_TF_HOST_BACKENDS="$HB"; expect "host_backends names the backend" "secondary|/drs-fsxn-secondary|"
drive "$RESOLVE" DRS_FSXN_HOST=APP03 FAKE_TF_HOST_BACKENDS="$HB" DRS_FSXN_BACKEND=default; expect "DRS_FSXN_BACKEND beats host_backends" "default|/drs-fsxn|"

# deferred minor (#125 phase 3): an FSx id that no entry has is named as such, not as "name one with --backend"
state "$TWO"
drive "FSX_ID=fs-0cccccccccccccccc; $RESOLVE"; expect_die "FSX_ID in no entry: says so" "file system fs-0cccccccccccccccc is not in /drs-fsxn/backends"
[[ "$OUT" != *"several file systems"* && "$OUT" == *"default=fs-0aaaaaaaaaaaaaaaa"* ]] && echo "PASS FSX_ID in no entry: lists each name's file system" \
  || { echo "FAIL FSX_ID in no entry wording: $OUT"; fail=1; }

# #237: one file system with two SVMs is two entries with the same fsxId; the id selects neither, and the message
# names both entries instead of claiming the id is not in the registry
SVM2='{"default":{"ontapHost":"198.51.100.10","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:a","svm":"svm1","paramPrefix":"/drs-fsxn","fsxId":"fs-0aaaaaaaaaaaaaaaa"},
 "test":{"ontapHost":"198.51.100.10","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:a","svm":"svm_test","paramPrefix":"/drs-fsxn-test","fsxId":"fs-0aaaaaaaaaaaaaaaa"}}'
state "$SVM2"
drive "FSX_ID=fs-0aaaaaaaaaaaaaaaa; $RESOLVE"; expect_die "FSX_ID shared by two SVM entries: names them" "file system fs-0aaaaaaaaaaaaaaaa serves several entries in /drs-fsxn/backends: default, test"
[[ "$OUT" != *"is not in"* && "$OUT" == *"--backend"* ]] && echo "PASS FSX_ID shared: asks for --backend, does not say it is missing" \
  || { echo "FAIL FSX_ID shared wording: $OUT"; fail=1; }
drive "$RESOLVE" DRS_FSXN_BACKEND=test FSX_ID=fs-0aaaaaaaaaaaaaaaa; expect "FSX_ID shared, named test" "test|/drs-fsxn-test|fs-0aaaaaaaaaaaaaaaa"

state "$ONE"
drive "$RESOLVE"; expect "one entry, none named" "secondary|/drs-fsxn-secondary|fs-0bbbbbbbbbbbbbbbb"

drive 'BACKEND=secondary; with_backend '"'"'{"action":"inspect"}'"'"
[[ "$OUT" == '{"action":"inspect","backend":"secondary"}' ]] && echo "PASS with_backend adds the name" \
  || { echo "FAIL with_backend: $OUT"; fail=1; }
drive 'BACKEND=; with_backend '"'"'{"action": "inspect"}'"'"
[[ "$OUT" == '{"action":"inspect"}' ]] && echo "PASS with_backend without a name" || { echo "FAIL with_backend empty: $OUT"; fail=1; }
drive 'valid_backend_name "Bad Name" && echo yes || echo no'; [[ "$OUT" == no ]] && echo "PASS invalid name" || { echo "FAIL invalid name: $OUT"; fail=1; }
drive 'valid_backend_name sec-2 && echo yes || echo no'; [[ "$OUT" == yes ]] && echo "PASS valid name" || { echo "FAIL valid name: $OUT"; fail=1; }
drive 'echo "D:$DEPLOY_PREFIX"' DRS_FSXN_PREFIX=/ov/; [[ "$OUT" == "D:/ov" ]] && echo "PASS DEPLOY_PREFIX from DRS_FSXN_PREFIX" \
  || { echo "FAIL DEPLOY_PREFIX: $OUT"; fail=1; }
# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
exit $fail
