# Shared fixtures for the test_onboard*.sh files (sourced). Needs $ROOT and $T.
mkdir -p "$T/bin" "$T/tf" "$T/actions"
ln -s "$ROOT/scripts/tests/fake_aws.py" "$T/bin/aws"
# Module outputs only (examples/existing); lab-only outputs are served when FAKE_TF_LAB=1.
cat >"$T/bin/terraform" <<'STUB'
#!/usr/bin/env bash
case "${@: -1}" in
  region) printf us-east-1 ;; orchestrator_function) printf drs-fsxn-orchestrator ;; param_prefix) printf /drs-fsxn ;;
  dr_subnet_id) printf subnet-0aaaaaaaaaaaaaaaa ;; isolated_security_group_id) printf sg-0bbbbbbbbbbbbbbbb ;;
  recovery_instance_profile) printf drs-fsxn-recovery ;; post_launch_document) printf drs-fsxn-post-launch ;;
  fsx_file_system_id) printf fs-0aaaaaaaaaaaaaaaa ;; source_boot_login_document) printf drs-fsxn-SourceBootLogin ;;
  svm_name) [[ "${FAKE_TF_SVM:-}" == 1 ]] && printf svm1 || exit 1 ;;
  source_instance_id) [[ "${FAKE_TF_LAB:-}" == 1 ]] && printf i-0123456789abcdef0 || exit 1 ;;
  source_hostname) [[ "${FAKE_TF_LAB:-}" == 1 ]] && printf APP01 || exit 1 ;;
  host_backends) [[ -n "${FAKE_TF_HOST_BACKENDS:-}" ]] || exit 1; printf '%s' "$FAKE_TF_HOST_BACKENDS" ;;
  *) exit 1 ;;
esac
STUB
chmod +x "$T/bin/terraform"

INST=i-0123456789abcdef0 IQN=iqn.1991-05.com.microsoft:app01
ARGS=(--instance-id "$INST" --hostname APP01 --iqn "$IQN")  # #196: one volume, no consistency group
LOG="$T/aws.log" STATE="$T/state.json"
FRESH='{"deploy":"MULTI_AZ_1","cmds":[],"agent":false,"record":null,
  "launch_cfg":{"copyPrivateIp":true,"copyTags":false,"launchDisposition":"STOPPED","targetInstanceTypeRightSizingMethod":"BASIC","postLaunchEnabled":false},
  "lt_data":{"InstanceType":"c5.xlarge","NetworkInterfaces":[{"DeviceIndex":0,"SubnetId":"subnet-0cccccccccccccccc","Groups":["sg-0dddddddddddddddd"]}]},
  "lt_version":1,"actions":[],
  "repl":{"stagingAreaSubnetId":"subnet-0cccccccccccccccc","dataPlaneRouting":"PUBLIC_IP","createPublicIP":true,"autoReplicateNewDisks":true},
  "cg_vols":[]}'
ONBOARDED='{"deploy":"MULTI_AZ_1","cmds":[],"agent":true,"tag":"APP01","deploy_tag":"drs-fsxn",
  "record":{"hostname":"APP01","iqn":"iqn.1991-05.com.microsoft:app01","instanceId":"i-0123456789abcdef0","volumes":{"DATA":"D"}},
  "launch_cfg":{"copyPrivateIp":false,"copyTags":true,"launchDisposition":"STARTED","targetInstanceTypeRightSizingMethod":"NONE","postLaunchEnabled":true},
  "lt_data":{"InstanceType":"t3.large","NetworkInterfaces":[{"DeviceIndex":0,"SubnetId":"subnet-0aaaaaaaaaaaaaaaa","Groups":["sg-0bbbbbbbbbbbbbbbb"],"AssociatePublicIpAddress":false}],
    "IamInstanceProfile":{"Name":"drs-fsxn-recovery"},"MetadataOptions":{"HttpTokens":"required"}},
  "lt_version":2,"actions":[{"actionId":"0f0f0f0f-aaaa-4aaa-8aaa-aaaaaaaaaaaa","actionCode":"drs-fsxn-post-launch","actionVersion":"$DEFAULT",
    "active":true,"optional":false,"order":2000,"category":"CONFIGURATION","name":"FSxN attach LUNs","type":"SSM_COMMAND","parameters":{}}],
  "repl":{"stagingAreaSubnetId":"subnet-0aaaaaaaaaaaaaaaa","dataPlaneRouting":"PRIVATE_IP","createPublicIP":false,"autoReplicateNewDisks":false,"stagingAreaTags":{"drs-fsxn:deployment":"drs-fsxn"}},
  "cg_vols":[]}'
MUTATING='^(drs (update-launch-configuration|update-replication-configuration|put-launch-action|initialize-service|start-replication|start-recovery)|ec2 (create-launch-template-version|modify-launch-template)|lambda invoke .*register_source|ec2 create-tags|ssm send-command .*AwsReplicationWindowsInstaller)'

reset() { printf '%s' "$1" >"$STATE"; : >"$LOG"; : >"$LOG.ontap"; }
run() { # run <script> args... ; stdout+stderr -> $T/out, rc -> $RC
  timeout 60 env -i PATH="$T/bin:${TEST_PATH:-/usr/bin:/bin}" HOME="$T" TF_DIR="$T/tf" ACTION_ID_DIR="$T/actions" \
    FAKE_AWS_LOG="$LOG" FAKE_AWS_STATE="$STATE" ${EXTRA_ENV:-} bash "$ROOT/scripts/$1" "${@:2}" >"$T/out" 2>&1
  RC=$?
  # Record every aws "service operation" made by onboard.sh runs, for the allowlist check at the end.
  [[ "$1" == onboard.sh ]] && awk 'NF>=2 {print $1, $2}' "$LOG" >>"$T/onboard_ops"
}
fail=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; sed 's/^/    | /' "$T/out" | tail -n 25; fail=1; }
line_of() { grep -nE -m1 -- "$1" "$LOG" | cut -d: -f1; }
no_mutations() { ! grep -qE "$MUTATING" "$LOG"; }

check_usage() { # name args...
  reset "$FRESH"; run onboard.sh "${@:2}"
  [[ $RC -eq 2 && ! -s "$LOG" ]] && ok "$1 exits 2, no aws call" || bad "$1 (rc=$RC, aws calls: $(wc -l <"$LOG"))"
}

# Allowlist: every aws "service operation" any onboard.sh run (incl. preflight, install-drs-agent, configure-drs,
# --drill) may make. Anything outside this set (ec2 reboot/terminate, drs terminate/delete, lambda delete, ...)
# fails the test. ssm send-command is allowed only because the agent installer and preflight's read-only
# ONTAP queries use it.
ONBOARD_ALLOWED_OPS='drs describe-job-log-items
drs describe-jobs
drs describe-recovery-instances
drs describe-replication-configuration-templates
drs describe-source-servers
drs get-launch-configuration
drs get-replication-configuration
drs list-launch-actions
drs put-launch-action
drs start-recovery
drs update-launch-configuration
drs update-replication-configuration
ec2 create-launch-template-version
ec2 create-tags
ec2 describe-instances
ec2 describe-launch-template-versions
ec2 describe-tags
ec2 modify-launch-template
fsx describe-file-systems
fsx describe-volumes
fsx describe-storage-virtual-machines
fsx tag-resource
iam get-instance-profile
lambda invoke
ssm describe-automation-executions
ssm describe-instance-information
ssm get-automation-execution
ssm get-command-invocation
ssm get-parameter
ssm list-associations
ssm put-parameter
ssm send-command
ssm start-associations-once'
finish() { # the last line of each test_onboard*.sh
  unexpected=$(sort -u "$T/onboard_ops" | grep -vxF "$ONBOARD_ALLOWED_OPS")
  if [[ -s "$T/onboard_ops" && -z "$unexpected" ]]; then ok "onboard.sh only made allowlisted aws operations"
  else echo "FAIL onboard.sh made aws operations outside the allowlist: ${unexpected:-<none recorded>}"; fail=1; fi
  # #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
  if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
  else echo "PASS no call the fake aws does not handle"; fi
  exit $fail
}
