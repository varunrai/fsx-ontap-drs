#!/usr/bin/env bash
# preflight.sh argument handling (#216): an option without a value is refused (exit 2) before any aws call,
# instead of looping forever on a failed `shift 2`.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"; printf '#!/bin/sh\necho "$@" >>"%s/aws.log"; exit 1\n' "$T" >"$T/bin/aws"; chmod +x "$T/bin/aws"
fail=0
INST=i-0123456789abcdef0 FSX=fs-0123456789abcdef0
run() { # run args... -> $OUT, $RC (124 = still running after 10 s)
  : >"$T/aws.log"
  OUT="$(timeout 10 env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/none" \
    bash "$ROOT/scripts/preflight.sh" "$@" 2>&1)"; RC=$?
}
refused() { # refused <label> <expected text> args...
  local label="$1" want="$2"; shift 2
  run "$@"
  if [[ $RC -eq 2 ]] && grep -q -- "$want" <<<"$OUT" && [[ ! -s "$T/aws.log" ]]; then echo "PASS $label"
  else echo "FAIL $label (rc=$RC)"; sed 's/^/    | /' <<<"$OUT" | head -5; fail=1; fi
}
for opt in --fsx-id --cg --svm --iqn --region --backend; do
  refused "$opt as the last argument, without a value: refused" "$opt needs a value" "$INST" --fsx-id "$FSX" "$opt"
done
refused "--fsx-id with an empty value: refused" "--fsx-id needs a value" "$INST" --fsx-id ""
refused "no --fsx-id: refused" "Usage:" "$INST"
refused "--backend with an invalid name: refused" "invalid --backend" "$INST" --fsx-id "$FSX" --backend "Bad Name"
refused "unknown argument: refused" "Usage:" "$INST" --fsx-id "$FSX" --bogus x
exit $fail
