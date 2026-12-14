#!/usr/bin/env bash
# Tests for scripts/check-no-ids.sh. Fixtures are created at runtime in a temp dir.
HERE="$(cd "$(dirname "$0")" && pwd)"
GATE="$HERE/../check-no-ids.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
fail=0
# Fixture values are built from fragments so this file holds no scannable literals.
ACCT="99999""9999999"; H="0abc1234""def567890"; AAB="0aaaaaaa""aaaaaaaab"
expect() { # name expected_rc content
  printf '%s\n' "$3" > "$T/f.txt"
  bash "$GATE" "$T/f.txt" >/dev/null 2>&1; rc=$?
  if [ "$rc" -eq "$2" ]; then echo "PASS $1"; else echo "FAIL $1 (rc=$rc, want $2)"; fail=1; fi
}
expect "12-digit number"        1 "account $ACCT"
# #320: a scan that fails is not a clean scan
bash "$GATE" "$T/does-not-exist" >/dev/null 2>"$T/err"; rc=$?
if [ "$rc" -eq 2 ] && grep -q "scan failed" "$T/err"; then echo "PASS a path that does not exist fails (rc 2)"
else echo "FAIL a path that does not exist (rc=$rc, want 2)"; fail=1; fi
expect "instance id"            1 "i-$H"
expect "email"                  1 "user@gm""ail.com"
expect "volume id"              1 "vol-$H"
expect "filesystem id"          1 "fs-$H"
expect "ssm id"                 1 "s-$H"
expect "arn with account"       1 "arn:aws:iam::$ACCT:role/x"
expect "placeholders allowed"   0 "123456789012 i-0123456789abcdef0 s-0123456789abcdef0 me@example.com noreply@github.com"
expect "repeated-char ids ok"   0 "i-0aaaaaaaaaaaaaaaa i-0bbbbbbbbbbbbbbbb"
expect "repeated-char with real digit still flagged" 1 "i-$AAB"
HX="0a1b2c3d""4e5f60789"; PH="0123456789""abcdef0"; FSH="0533b620""7d2d62fae"
expect "sg id flagged"          1 "sg-$HX"
expect "subnet id flagged"      1 "subnet-$HX"
expect "vpc id flagged"         1 "vpc-$HX"
expect "snap id flagged"        1 "snap-$HX"
expect "eni id flagged"         1 "eni-$HX"
expect "rtb id flagged"         1 "rtb-$HX"
expect "vpc placeholder ok"     0 "vpc-$PH subnet-$PH sg-$PH"
expect "fs placeholder ok"      0 "fs-$PH vol-$PH"
expect "other fs id flagged"    1 "fs-$FSH"
expect "other vol id flagged"   1 "vol-$FSH"
expect "launch template id flagged" 1 "lt-$HX"
expect "launch template placeholder ok" 0 "lt-$PH lt-0aaaaaaaaaaaaaaaa"
expect "repeated sg ok"         0 "sg-0bbbbbbbbbbbbbbbb"
expect "repeated sg+digit flagged" 1 "sg-$AAB"

# Default mode (no path args) inside a git work tree scans tracked files only.
R="$T/repo"; mkdir -p "$R"
( cd "$R" && git init -q && git config user.email t@example.com && git config user.name t \
  && printf 'secret.tfvars\n' >.gitignore && printf 'clean content\n' >ok.txt \
  && printf 'id = i-%s\n' "$H" >secret.tfvars && git add .gitignore ok.txt && git commit -qm init )
out=$(cd "$R" && bash "$GATE" 2>&1); rc=$?
if [ "$rc" -eq 0 ] && ! printf '%s' "$out" | grep -q "$H" && ! printf '%s' "$out" | grep -q secret.tfvars; then
  echo "PASS default mode ignores git-ignored files (not scanned, not printed)"; else echo "FAIL default mode ignored file (rc=$rc out=$out)"; fail=1; fi
printf 'id = i-%s\n' "$H" >"$R/tracked.txt"; ( cd "$R" && git add tracked.txt )
out=$(cd "$R" && bash "$GATE" 2>&1); rc=$?
if [ "$rc" -ne 0 ] && printf '%s' "$out" | grep -q tracked.txt; then echo "PASS default mode flags tracked file"; else echo "FAIL default mode tracked (rc=$rc)"; fail=1; fi
out=$(cd "$R" && bash "$GATE" secret.tfvars 2>&1); rc=$?
if [ "$rc" -ne 0 ]; then echo "PASS explicit path still scans ignored file"; else echo "FAIL explicit path (rc=$rc)"; fail=1; fi
exit $fail
