#!/usr/bin/env bash
# Tests for scripts/check-no-ids.sh. Fixtures are created at runtime in a temp dir.
HERE="$(cd "$(dirname "$0")" && pwd)"
GATE="$HERE/../check-no-ids.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0
expect() { # name expected_rc content
  printf '%s\n' "$3" > "$T/f.txt"
  bash "$GATE" "$T/f.txt" >/dev/null 2>&1; rc=$?
  if [ "$rc" -eq "$2" ]; then echo "PASS $1"; else echo "FAIL $1 (rc=$rc, want $2)"; fail=1; fi
}
expect "12-digit number"        1 "account 999999999999"
expect "instance id"            1 "i-0abc1234def567890"
expect "email"                  1 "user@gmail.com"
expect "volume id"              1 "vol-0abc1234def567890"
expect "filesystem id"          1 "fs-0abc1234def567890"
expect "ssm id"                 1 "s-0abc1234def567890"
expect "arn with account"       1 "arn:aws:iam::999999999999:role/x"
expect "placeholders allowed"   0 "123456789012 i-0123456789abcdef0 s-0123456789abcdef0 me@example.com noreply@github.com"
expect "repeated-char ids ok"   0 "i-0aaaaaaaaaaaaaaaa i-0bbbbbbbbbbbbbbbb"
expect "repeated-char with real digit still flagged" 1 "i-0aaaaaaaaaaaaaaab"
exit $fail
