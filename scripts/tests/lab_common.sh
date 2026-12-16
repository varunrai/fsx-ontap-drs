# Shared fixtures for test_lab_down*.sh / test_lab_up.sh (sourced). Needs $ROOT, $T, $LOG, $STATE.
mkdir -p "$T/bin" "$T/tf" "$T/actions"   # actions: ACTION_ID_DIR, never the real scripts/ folder
ln -s "$ROOT/scripts/tests/fake_aws.py" "$T/bin/aws"
# Fake terraform: logs every call to $FAKE_AWS_LOG; outputs exist while $T/tfstate exists; destroy removes it.
cat >"$T/bin/terraform" <<'STUB'
#!/usr/bin/env bash
echo "terraform $*" >>"$FAKE_AWS_LOG"
sub=""; for w in "$@"; do case "$w" in -*) ;; *) sub="$w"; break ;; esac; done
case "$sub" in
  init) exit 0 ;;
  apply) : >"$FAKE_TF_STATE" ; exit 0 ;;
  destroy) [[ -n "${FAKE_TF_FAIL_ONCE:-}" && -e "$FAKE_TF_FAIL_ONCE" ]] && { rm -f "$FAKE_TF_FAIL_ONCE"; m="${FAKE_TF_FAIL_MSG:-DependencyViolation}"; echo "Error: ${m//_/ }" >&2; exit 1; }
           rm -f "$FAKE_TF_STATE"; exit 0 ;;
  state) [[ -n "${FAKE_TF_STATE_ERR:-}" ]] && { echo "$FAKE_TF_STATE_ERR" >&2; exit 1; }
         [[ " $* " == *" rm "* ]] && exit 0
         [[ -e "$FAKE_TF_STATE" ]] && { echo aws_vpc.lab; [[ -n "${FAKE_TF_STATE_EXTRA:-}" ]] && echo "$FAKE_TF_STATE_EXTRA"; }; exit 0 ;;
esac
[[ -e "$FAKE_TF_STATE" ]] || exit 1
case "${@: -1}" in
  region) printf us-east-1 ;; orchestrator_function) printf drs-fsxn-orchestrator ;; param_prefix) printf /drs-fsxn ;;
  vpc_id) printf vpc-0aaaaaaaaaaaaaaaa ;; source_instance_id) printf i-0123456789abcdef0 ;; source_hostname) printf APP01 ;;
  host_backends) [[ -n "${FAKE_TF_HOST_BACKENDS:-}" ]] || exit 1; printf '%s' "$FAKE_TF_HOST_BACKENDS" ;;
  backends) [[ -n "${FAKE_TF_BACKENDS:-}" ]] || exit 1; printf '%s' "$FAKE_TF_BACKENDS" ;;
  sources) one='{"APP01":"i-0123456789abcdef0"}'; printf '%s' "${FAKE_TF_SOURCES:-$one}" ;;
  fsx_file_system_ids) fs='{"primary":"fs-0aaaaaaaaaaaaaaaa"}'; printf '%s' "${FAKE_TF_FSX_IDS:-$fs}" ;;
  fsx_file_system_id) printf fs-0aaaaaaaaaaaaaaaa ;;
  lab_setup_document) printf drs-fsxn-LabSetup ;; iscsi_ips) printf '["10.0.1.10","10.0.2.10"]' ;;
  lock_max_hours) [[ -n "${FAKE_TF_LOCK_MAX_HOURS:-}" ]] || exit 1; printf '%s' "$FAKE_TF_LOCK_MAX_HOURS" ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$T/bin/terraform"
LOG="$T/calls.log" STATE="$T/state.json" TFSTATE="$T/tfstate"
FULL='{"deploy":"MULTI_AZ_1","cmds":[],"agent":true,"record":null,
  "recovery_instances":["i-0eeeeeeeeeeeeeeee"],"no_lambda":false,
  "params":{"host":["/drs-fsxn/host/APP01"],"disks":["/drs-fsxn/disks/APP01"],"onboarding":["/drs-fsxn/onboarding/APP01"]},
  "sgs":[["sg-0111111111111111","default","default VPC security group"],
         ["sg-0222222222222222","drs-replication","AWS Elastic Disaster Recovery Replication Server Security Group"],
         ["sg-0333333333333333","x","AWS Elastic Disaster Recovery Conversion Server Security Group"]],
  "volumes":[["vol-0aaaaaaaaaaaaaaaa",100,"available"]],"snapshots":[["snap-0aaaaaaaaaaaaaaaa",100,"completed"]]}'
reset() { printf '%s' "$1" >"$STATE"; : >"$LOG"; if [[ "${2:-up}" == up ]]; then : >"$TFSTATE"; else rm -f "$TFSTATE"; fi; }
run() { # run <script> args... ; EXTRA_ENV adds variables; stdout+stderr -> $T/out, rc -> $RC
  timeout 60 env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/tf" FAKE_AWS_LOG="$LOG" FAKE_AWS_STATE="$STATE" \
    ACTION_ID_DIR="$T/actions" FAKE_TF_STATE="$TFSTATE" LAB_DOWN_SLEEP=0 ${EXTRA_ENV:-} bash "$ROOT/scripts/$1" "${@:2}" >"$T/out" 2>&1
  RC=$?
}
fail=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; sed 's/^/    | /' "$T/out" | tail -n 25; fail=1; }
line_of() { grep -nE -m1 -- "$1" "$LOG" | cut -d: -f1; }

# Shared by the test_lab_down*.sh files.
DELETES='delete-volume|delete-snapshot|--force'  # the default run never deletes these
AID="$T/actions/.launch-action-id-"
X='i-0bbbbbbbbbbbbbbbb'; XS='s-0bbbbbbbbbbbbbbbb'
EXTRA_STATE() { jq -c --arg x "$X" --arg s "$XS" '.extra_servers=[[$s,$x]] | .extra_recovery_snapshots=["snap-0bbbbbbbbbbbbbbbb"] | .snapshots += [["snap-0bbbbbbbbbbbbbbbb",100,"completed"]]' <<<"$FULL"; }
HB3='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa"},"APP02":{"backend":"secondary","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn-secondary","fsx_file_system_id":"fs-0bbbbbbbbbbbbbbbb"}}'
BK='{"default":{"param_prefix":"/drs-fsxn","file_system_id":"fs-0aaaaaaaaaaaaaaaa","svm_name":"svm1"},"secondary":{"param_prefix":"/drs-fsxn-secondary","file_system_id":"fs-0bbbbbbbbbbbbbbbb","svm_name":"svm2"}}'
TWO_FS="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"$X\"} FAKE_TF_HOST_BACKENDS=$HB3 FAKE_TF_BACKENDS=$BK FAKE_TF_FSX_IDS={\"primary\":\"fs-0aaaaaaaaaaaaaaaa\",\"secondary\":\"fs-0bbbbbbbbbbbbbbbb\"}"
finish() { # the last line of each test_lab_down*.sh
  # #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
  if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
  else echo "PASS no call the fake aws does not handle"; fi
  exit $fail
}
