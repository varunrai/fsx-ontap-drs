#!/usr/bin/env bash
# Run the hermetic shell tests (scripts/tests/test_*.sh), JOBS files at a time (default: the number of CPUs).
# Each file's output is printed in one piece, in name order; exit 1 if any file failed.
# Usage: scripts/tests/run.sh [test_file...]
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="$(mktemp -d)"; trap 'rm -rf "$OUT"' EXIT
JOBS="${JOBS:-$(nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4)}"
(( $# )) || set -- "$DIR"/test_*.sh

# $BASH: the tests run under the bash that runs this script (macOS: Homebrew's, not /bin/bash 3.2)
printf '%s\0' "$@" | BASH_BIN="$BASH" OUT="$OUT" xargs -0 -n1 -P "$JOBS" "$BASH" -c '
  log="$OUT/$(basename "$1")"; start=$SECONDS
  "$BASH_BIN" "$1" >"$log.log" 2>&1
  echo "$? $((SECONDS - start))" >"$log.rc"' _

failed=()
for t in "$@"; do
  n="$(basename "$t")"; rc=1 secs=?
  [[ -s "$OUT/$n.rc" ]] && read -r rc secs <"$OUT/$n.rc"
  echo "=== $t (rc $rc, ${secs}s)"
  cat "$OUT/$n.log" 2>/dev/null
  (( rc == 0 )) || failed+=("$n")
done
if (( ${#failed[@]} )); then echo "FAILED: ${failed[*]}"; exit 1; fi
echo "all $# test files passed"
