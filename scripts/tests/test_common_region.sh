#!/usr/bin/env bash
# Hermetic test of scripts/common.sh region/FN/PREFIX precedence (stub terraform, no AWS).
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin" "$T/tf"
cat >"$T/bin/terraform" <<'STUB'
#!/usr/bin/env bash
case "${@: -1}" in region) printf tfregion ;; orchestrator_function) printf tf-fn ;; param_prefix) printf /tf/prefix ;; *) exit 1 ;; esac
STUB
chmod +x "$T/bin/terraform"
fail=0
check() { # name expected cmd-env...
  local name="$1" want="$2"; shift 2
  local got; got="$(env -u REGION -u AWS_REGION -u AWS_DEFAULT_REGION -u FN -u PREFIX -u DRS_FSXN_FN -u DRS_FSXN_PREFIX \
    PATH="$T/bin:$PATH" "$@" bash -c ". '$ROOT/scripts/common.sh'; echo \"\$REGION|\$FN|\$PREFIX\"" 2>&1)"
  [[ "$got" == "$want" ]] && echo "PASS $name" || { echo "FAIL $name: got '$got' want '$want'"; fail=1; }
}
check "terraform beats stale AWS_REGION" "tfregion|tf-fn|/tf/prefix" TF_DIR="$T/tf" AWS_REGION=stale AWS_DEFAULT_REGION=stale
check "explicit REGION beats terraform" "explicit|tf-fn|/tf/prefix" TF_DIR="$T/tf" REGION=explicit AWS_REGION=stale
check "generic FN/PREFIX ignored" "tfregion|tf-fn|/tf/prefix" TF_DIR="$T/tf" FN=other PREFIX=/other
check "namespaced overrides honoured" "tfregion|ov-fn|/ov" TF_DIR="$T/tf" DRS_FSXN_FN=ov-fn DRS_FSXN_PREFIX=/ov
check "AWS_REGION fallback without terraform" "fallback||" TF_DIR="$T/none" AWS_REGION=fallback
check "AWS_DEFAULT_REGION fallback" "dflt||" TF_DIR="$T/none" AWS_DEFAULT_REGION=dflt
check "nothing set is empty, no crash" "||" TF_DIR="$T/none"
# AWS CLI v2 pages long output into less when attached to a terminal; a script would wait for a keypress (#102).
# common.sh must export an empty AWS_PAGER so every aws call it makes (and child scripts) never pages.
got="$(env AWS_PAGER=less TF_DIR="$T/none" PATH="$T/bin:$PATH" bash -c ". '$ROOT/scripts/common.sh'; env" 2>&1 | grep -c '^AWS_PAGER=$')"
[[ "$got" == 1 ]] && echo "PASS common.sh exports an empty AWS_PAGER (no pager even if the operator set one)" \
  || { echo "FAIL AWS_PAGER not exported empty"; fail=1; }
exit $fail
