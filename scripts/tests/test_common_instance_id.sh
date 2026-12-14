#!/usr/bin/env bash
# require_instance_id guards the AWS CLI filter shorthand (Key=InstanceIds,Values=<id>) in common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/bin"; printf '#!/bin/sh\necho "$@" >>"%s/aws.log"; exit 1\n' "$T" >"$T/bin/aws"; chmod +x "$T/bin/aws"
fail=0
call() { # call <function> <id>
  env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" REGION=us-east-1 TF_DIR="$T/none" bash -c ". '$ROOT/scripts/common.sh'; \"\$@\"" _ "$@" 2>&1
}
for id in 'i-xyz' 'Key=InstanceIds,Values=i-0abc' 'i-0abc,i-0def' '' 'i-0123456789ABCDEF0'; do
  for fn in require_instance_id wait_ssm_online; do
    out="$(call "$fn" "$id")"; rc=$?
    if [[ $rc -ne 0 ]] && grep -q 'invalid instance id' <<<"$out" && [[ ! -s "$T/aws.log" ]]; then echo "PASS $fn rejects '$id' before any aws call"
    else echo "FAIL $fn '$id' rc=$rc: $out"; fail=1; fi
  done
done
out="$(call require_instance_id i-0123456789abcdef0)" && echo "PASS accepts a valid id" || { echo "FAIL valid id: $out"; fail=1; }
exit $fail
