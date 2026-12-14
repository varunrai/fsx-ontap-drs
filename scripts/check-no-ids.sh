#!/usr/bin/env bash
# Scrub gate: fail if real-looking AWS identifiers or e-mail addresses are present.
# Usage: scripts/check-no-ids.sh [path...]
#   No paths inside a git work tree: scan only tracked files, so git-ignored local
#   files (tfvars, tfstate) are never scanned or printed. No paths outside git: scan the cwd.
#   Explicit paths are scanned as given.
# Exit 0 when clean; exit 1 and print file:line:match for every hit.
#
# Detects: 12-digit numbers, i-/vol-/fs-/s-/sg-/subnet-/vpc-/snap-/eni-/rtb- ids, ARNs with account ids, e-mails.
# Allowlist (never reported):
#   - the synthetic placeholders 123456789012, <prefix>-0123456789abcdef0
#     (any id prefix, e.g. i-, fs-, vol-, vpc-), any address @example.com, noreply@github.com
#   - obviously synthetic test ids: an id whose hex part is a single repeated
#     character after stripping leading zeros (e.g. i-0aaaaaaaaaaaaaaaa,
#     i-0bbbbbbbbbbbbbbbb). One differing character makes it a hit.
#   - anything under .git/, .terraform/ or .superpowers/ (git-ignored scratch)
set -u
# #320: mapfile -d needs bash >= 4.4; an older bash (macOS ships 3.2) must fail, never pass without scanning.
if [ "${BASH_VERSINFO[0]}" -lt 4 ] || { [ "${BASH_VERSINFO[0]}" -eq 4 ] && [ "${BASH_VERSINFO[1]}" -lt 4 ]; }; then
  echo "check-no-ids: bash >= 4.4 is required (this is $BASH_VERSION)" >&2
  exit 2
fi
if [ $# -eq 0 ]; then
  if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    cd "$(git rev-parse --show-toplevel)" || exit 2
    mapfile -d '' -t _tracked < <(git ls-files -z)
    [ ${#_tracked[@]} -eq 0 ] && exit 0
    set -- "${_tracked[@]}"
  else
    set -- .
  fi
fi

PATTERN='(^|[^0-9A-Za-z])[0-9]{12}([^0-9]|$)'                           # 12-digit numbers (account ids)
PATTERN+='|\b(i|vol|fs|sg|subnet|vpc|snap|eni|rtb|lt)-[0-9a-f]{8,17}\b'  # resource ids
PATTERN+='|\bs-[0-9a-f]{17}\b'                                           # DRS source server ids
PATTERN+='|arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:[0-9]{12}:'               # ARNs with an account id
PATTERN+='|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'               # e-mail addresses
# TOKEN: the bare identifier inside a match (drops the boundary characters of the 12-digit alternative)
TOKEN='[0-9]{12}|(i|vol|fs|sg|subnet|vpc|snap|eni|rtb|lt|s)-[0-9a-f]+|arn:aws[^ ]*'
TOKEN+='|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'

# #320: grep's own failure (a path that does not exist, an unreadable file) is status 2; it must fail the gate, so the
# matches go through a file and the status is kept, instead of being lost in a pipe.
_raw="$(mktemp)"; _err="$(mktemp)"; trap 'rm -f "$_raw" "$_err"' EXIT
grep -rInoE --binary-files=without-match --exclude-dir=.git --exclude-dir=.terraform \
  --exclude-dir=.superpowers "$PATTERN" "$@" >"$_raw" 2>"$_err"
if [ $? -eq 2 ]; then
  echo "check-no-ids: the scan failed, nothing was checked: $(head -c 300 "$_err")" >&2
  exit 2
fi

hits=$(while IFS= read -r line; do
      m="${line#*:}"; m="${m#*:}"          # strip file:line:
      tok=$(printf '%s' "$m" | grep -oE "$TOKEN" | head -n1)
      [ -z "$tok" ] && tok="$m"
      case "$tok" in
        123456789012|*-0123456789abcdef0|noreply@github.com|*@example.com) continue ;;
        arn:aws*) printf '%s' "$tok" | grep -qE ':123456789012:' && continue ;;
        i-*|vol-*|fs-*|s-*|sg-*|subnet-*|vpc-*|snap-*|eni-*|rtb-*|lt-*)
          hex="${tok#*-}"; hex="${hex#"${hex%%[!0]*}"}"
          if [ -n "$hex" ] && ! printf '%s' "$hex" | grep -qE '[^'"${hex:0:1}"']'; then continue; fi ;;
      esac
      printf '%s:%s\n' "${line%%:*}:$(printf '%s' "${line#*:}" | cut -d: -f1)" "$tok"
    done <"$_raw")

if [ -n "$hits" ]; then printf '%s\n' "$hits"; exit 1; fi
exit 0
