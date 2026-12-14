#!/usr/bin/env bash
# Hermetic test of scripts/common.sh tf_out / tf_out_json (#328): every output is read once when common.sh is
# sourced; a name the cache lacks falls back to its own terraform call; tf_out_reload reads them again.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/tf"
cat >"$T/bin/terraform" <<'STUB'
#!/usr/bin/env bash
echo "$*" >>"$T_LOG"
if [[ "${@: -1}" == -json ]]; then  # every output
  [[ -n "${T_ALL_FAILS:-}" ]] && exit 1
  cat "$T_OUTPUTS"; exit 0
fi
case "${@: -1}" in only_by_name) printf by-name ;; region) printf by-name-region ;; *) exit 1 ;; esac
STUB
chmod +x "$T/bin/terraform"
cat >"$T/outputs.json" <<'JSON'
{"region": {"value": "ap-southeast-1", "type": "string", "sensitive": false},
 "orchestrator_function": {"value": "drs-fsxn-orchestrator", "type": "string", "sensitive": false},
 "param_prefix": {"value": "/drs-fsxn", "type": "string", "sensitive": false},
 "lock_max_hours": {"value": 3, "type": "number", "sensitive": false},
 "sources": {"value": {"APP01": "i-0123456789abcdef0"}, "type": ["map", "string"], "sensitive": false},
 "status_page_url": {"value": null, "type": "string", "sensitive": false}}
JSON
fail=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fail=1; }
run() { # run '<bash after sourcing common.sh>' [env...]
  local code="$1"; shift
  : >"$T/log"
  env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/tf" T_LOG="$T/log" T_OUTPUTS="$T/outputs.json" "$@" \
    bash -c ". '$ROOT/scripts/common.sh'; $code" 2>/dev/null
}

got="$(run 'echo "$(tf_out region)|$(tf_out lock_max_hours)|$(tf_out_json sources)|$REGION"')"
[[ "$got" == 'ap-southeast-1|3|{"APP01":"i-0123456789abcdef0"}|ap-southeast-1' ]] && ok "values from the one read" \
  || bad "values: $got"
[[ "$(wc -l <"$T/log")" -eq 1 ]] && ok "one terraform call for every lookup" || bad "calls: $(tr '\n' ';' <"$T/log")"
got="$(run 'tf_out only_by_name')"
[[ "$got" == by-name ]] && grep -q 'output -raw only_by_name' "$T/log" && ok "a name the cache lacks falls back" \
  || bad "fallback: $got"
run 'tf_out status_page_url' >/dev/null; rc=$?
[[ $rc -ne 0 ]] && ok "a null output fails like terraform output -raw" || bad "null output rc=$rc"
run 'tf_out_json sources >/dev/null' >/dev/null; rc=$?
got="$(run 'tf_out region' T_ALL_FAILS=1)"
[[ "$got" == by-name-region ]] && ok "without the full read every lookup asks terraform by name" || bad "no cache: $got"
got="$(run 'printf %s "$(tf_out region)"; printf "%s" "{\"region\":{\"value\":\"us-east-1\"}}" >"$T_OUTPUTS"; tf_out_reload; printf "|%s" "$(tf_out region)"')"
[[ "$got" == "ap-southeast-1|us-east-1" ]] && ok "tf_out_reload reads the outputs again" || bad "reload: $got"
exit $fail
