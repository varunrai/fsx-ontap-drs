#!/usr/bin/env bash
# Hermetic tests for scripts/onboard.sh and the generalised install-drs-agent.sh / configure-drs.sh /
# drs-test.sh. A stateful fake `aws` (tests/fake_aws.py) and a fake `terraform` sit first on PATH;
# no AWS credentials or network are used. Every aws invocation is logged and asserted on.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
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

# (a) --help
reset "$FRESH"; run onboard.sh --help
[[ $RC -eq 0 ]] && grep -q 'Usage:' "$T/out" && [[ ! -s "$LOG" ]] && ok "--help exits 0 with usage" || bad "--help (rc=$RC)"

# (b) argument validation: exit 2 before any AWS call
check_usage() { # name args...
  reset "$FRESH"; run onboard.sh "${@:2}"
  [[ $RC -eq 2 && ! -s "$LOG" ]] && ok "$1 exits 2, no aws call" || bad "$1 (rc=$RC, aws calls: $(wc -l <"$LOG"))"
}
check_usage "no args"
check_usage "invalid instance id" --instance-id i-xyz --hostname APP01 --iqn "$IQN"
check_usage "instance id with injection" --instance-id "i-0123456789abcdef0;ls" --hostname APP01 --iqn "$IQN"
check_usage "hostname too long" --instance-id "$INST" --hostname ABCDEFGHIJKLMNOP --iqn "$IQN"
check_usage "hostname with quote" --instance-id "$INST" --hostname "APP'01" --iqn "$IQN"
check_usage "iqn without iqn. prefix" --instance-id "$INST" --hostname APP01 --iqn eui.0123
check_usage "cg with injection" "${ARGS[@]:0:6}" --cg "cg'; Remove-Item C:\\"
check_usage "missing hostname" --instance-id "$INST" --iqn "$IQN"
check_usage "flag without value" --instance-id "$INST" --hostname APP01 --iqn
check_usage "unknown flag" "${ARGS[@]}" --bogus x
check_usage "settings not an object" "${ARGS[@]}" --settings '[1]'
check_usage "ladder syntax" "${ARGS[@]}" --ladder "hourly:24"
check_usage "ladder injection" "${ARGS[@]}" --ladder "hourly:24:24;ls"
reset "$FRESH"; run preflight.sh i-nothex --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "preflight rejects invalid instance id" || bad "preflight invalid instance id (rc=$RC)"

# (c) fully onboarded canned state: exit 0, no mutating call
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}"
if [[ $RC -eq 0 ]] && no_mutations && grep -q 'fsx describe-file-systems' "$LOG"; then ok "onboarded state: rerun exits 0, no mutating calls"
else bad "onboarded state (rc=$RC): $(grep -E "$MUTATING" "$LOG" | cut -c1-80 | tr '\n' ';')"; fi
[[ "$(jq -r .lt_version "$STATE")" == 2 ]] && ok "onboarded state: no new launch template version" || bad "launch template version changed"

# #317: the DiskReport association targets drs-fsxn:deployment; onboarding sets it, a rerun leaves it alone
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
grep -q '^ec2 create-tags .*Key=drs-fsxn:deployment,Value=drs-fsxn' "$LOG" && ok "onboarding tags drs-fsxn:deployment" \
  || bad "no drs-fsxn:deployment tag (rc=$RC)"

# (d) preflight fail aborts before any mutating call
reset "${FRESH/MULTI_AZ_1/SINGLE_AZ_1}"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && no_mutations && grep -q 'fsx_multi_az *FAIL' "$T/out" \
  && ok "preflight fail aborts (rc=$RC), no mutating calls" || bad "preflight fail (rc=$RC)"

# #279: --iqn is compared with the IQN the host reports over SSM; another server's IQN stops the onboarding
reset "$FRESH"; run onboard.sh --instance-id "$INST" --hostname APP01 --iqn iqn.1991-05.com.microsoft:app02
[[ $RC -ne 0 ]] && no_mutations && grep -q 'host_iqn *FAIL.*app02 is not this host' "$T/out" \
  && ok "another server's --iqn fails the preflight, no mutating calls" || bad "wrong --iqn (rc=$RC)"
reset "$FRESH"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --iqn "$IQN"
[[ $RC -eq 0 ]] && grep -q 'host_iqn *PASS.*read from the host' "$T/out" && grep -q 'Get-InitiatorPort' "$STATE" \
  && ok "the host's own --iqn passes and is still read over SSM" || bad "own --iqn (rc=$RC)"

# (e) fresh state: mutating calls in order preflight -> agent -> register_source -> launch template/trigger
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
p=$(line_of '^fsx describe-file-systems'); i=$(line_of 'ssm send-command .*AwsReplicationWindowsInstaller')
r=$(line_of 'lambda invoke .*register_source'); u=$(line_of '^drs update-launch-configuration')
c=$(line_of '^ec2 create-launch-template-version'); m=$(line_of '^ec2 modify-launch-template')
a=$(line_of '^drs put-launch-action')
if [[ $RC -eq 0 && -n "$p" && -n "$i" && -n "$r" && -n "$u" && -n "$c" && -n "$m" && -n "$a" ]] \
   && (( p < i && i < r && r < u && u < c && c < m && m < a )); then ok "fresh state: order preflight($p) agent($i) register($r) launch($u,$c,$m) trigger($a)"
else bad "fresh order (rc=$RC p=$p i=$i r=$r u=$u c=$c m=$m a=$a)"; fi
grep -q -- '--devices' "$LOG" && ! grep -E 'ssm send-command' "$LOG" | grep -q 'APP01\|cg_app01\|iqn\.' \
  && ok "user values never reach PowerShell source" || bad "user value in PowerShell source"
jq -e '.lt_data.NetworkInterfaces[0].SubnetId == "subnet-0aaaaaaaaaaaaaaaa" and .lt_data.NetworkInterfaces[0].Groups == ["sg-0bbbbbbbbbbbbbbbb"]
  and .lt_data.IamInstanceProfile.Name == "drs-fsxn-recovery" and (.record | has("consistencyGroup") | not)
  and (.actions | length) == 1 and .actions[0].actionCode == "drs-fsxn-post-launch"' "$STATE" >/dev/null \
  && ok "fresh state: module outputs used (no lab outputs available)" || bad "fresh state result $(cat "$STATE")"

# (f) rerun after the fresh run: idempotent
: >"$LOG"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && no_mutations && [[ "$(jq -r .lt_version "$STATE")" == 2 && "$(jq '.actions|length' "$STATE")" == 1 ]] \
  && ok "second run after fresh: exits 0, no mutating calls" || bad "second run (rc=$RC): $(grep -E "$MUTATING" "$LOG" | cut -c1-80 | tr '\n' ';')"

# (g) a changed setting updates only the host record
: >"$LOG"; run onboard.sh "${ARGS[@]}" --settings '{"allowFenceStop":true}'
[[ $RC -eq 0 && $(grep -cE "$MUTATING" "$LOG") -eq 1 ]] && grep -q 'register_source' "$LOG" \
  && ok "changed setting: only register_source is called" || bad "changed setting (rc=$RC)"

# (h) overrides beat Terraform outputs; --drill runs drs-test.sh drill
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}" --isolated-sg-id sg-0eeeeeeeeeeeeeeee --drill
[[ $RC -eq 0 ]] && grep -q 'create-launch-template-version.*sg-0eeeeeeeeeeeeeeee' "$LOG" \
  && grep -q '^drs start-recovery --is-drill' "$LOG" && ok "--isolated-sg-id override and --drill" || bad "override/drill (rc=$RC)"

# (i) lab scripts keep working with no arguments when TF_DIR has lab outputs
reset "$FRESH"; EXTRA_ENV="FAKE_TF_LAB=1" run install-drs-agent.sh
r1=$RC; EXTRA_ENV="FAKE_TF_LAB=1" run configure-drs.sh
[[ $r1 -eq 0 && $RC -eq 0 ]] && grep -q "ssm send-command --instance-ids $INST" "$LOG" \
  && grep -q 'update-replication-configuration .*subnet-0aaaaaaaaaaaaaaaa' "$LOG" && grep -q '^drs put-launch-action' "$LOG" \
  && ok "lab path: install-drs-agent.sh and configure-drs.sh with no args" || bad "lab path (rc=$r1/$RC)"
reset "$ONBOARDED"; EXTRA_ENV="FAKE_TF_LAB=1" run drs-test.sh drill
[[ $RC -eq 0 ]] && grep -q 'start-recovery --is-drill' "$LOG" && ok "lab path: drs-test.sh drill" || bad "drs-test lab (rc=$RC)"
reset "$ONBOARDED"; EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh drill
[[ $RC -eq 0 ]] && ok "drs-test.sh drill with DRS_FSXN_HOST/SRC and no lab outputs" || bad "drs-test env (rc=$RC)"
grep -q '^i-0bbbbbbbbbbbbbbbb$' "$T/out" && ok "drs-test.sh drill prints the recovery instance" || bad "no instance printed"

# #282: a drill that fails at any stage exits non-zero and says why
printf '#!/bin/sh\nexit 0\n' >"$T/bin/sleep"; chmod +x "$T/bin/sleep"  # the waits below need no real time
DRS_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST DRS_TEST_JOB_POLLS=2 DRS_TEST_RUN_POLLS=2"
reset "$(jq -c '.job_status="STARTED"' <<<"$ONBOARDED")"; EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'still STARTED after the wait' "$T/out" && ok "drill job that never completes: rc $RC" \
  || bad "job never completes (rc=$RC)"
reset "$(jq -c '.launch_status="FAILED" | .launch_instance="None"' <<<"$ONBOARDED")"; EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'without a launched instance (launch FAILED, instance None)' "$T/out" \
  && ! grep -q 'launchActionsStatus' "$LOG" && ok "failed launch: rc $RC, no post-launch wait" || bad "failed launch (rc=$RC)"
reset "$(jq -c '.runs=[{"action":"FSxN attach LUNs","status":"FAILED","failure":"Automation failed"}]' <<<"$ONBOARDED")"
EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'post-launch action failed on i-0bbbbbbbbbbbbbbbb: FSxN attach LUNs: FAILED Automation failed' "$T/out" \
  && grep -q 'terminate i-0bbbbbbbbbbbbbbbb' "$T/out" && ok "failed post-launch action: rc $RC, names the instance" \
  || bad "failed post-launch (rc=$RC)"
# lab run 12: DRS's run of the trigger was ended by the restart after its post-launch conversion; the attach Automation
# for the instance decides then (another instance's Automation does not count)
reset "$(jq -c '.runs=[{"action":"FSxN attach LUNs","status":"FAILED"}] | .attach_execs=[
  {"id":"e-other","instance":"i-0cccccccccccccccc","status":"Success"},
  {"id":"e-attach","instance":"i-0bbbbbbbbbbbbbbbb","status":"Success"}]' <<<"$ONBOARDED")"
EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -eq 0 ]] && grep -q 'attach Automation e-attach for i-0bbbbbbbbbbbbbbbb succeeded' "$T/out" \
  && grep -q '^i-0bbbbbbbbbbbbbbbb$' "$T/out" && ok "DRS action failed, its attach succeeded: rc 0, says so" \
  || bad "DRS action failed, attach succeeded (rc=$RC)"
reset "$(jq -c '.runs=[{"action":"FSxN attach LUNs","status":"FAILED"}] | .attach_execs=[
  {"id":"e-attach","instance":"i-0bbbbbbbbbbbbbbbb","status":"Failed"}]' <<<"$ONBOARDED")"
EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'FSxN attach LUNs: FAILED ; attach Automation e-attach: Failed' "$T/out" \
  && ok "DRS action and attach both failed: rc $RC, names the Automation" || bad "attach failed too (rc=$RC)"
# lab run 12: DRS terminates the instance of a real recovery when it launches another drill or recovery for the server
reset "$(jq -c '.live_recovery="i-0cccccccccccccccc"' <<<"$ONBOARDED")"; EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'i-0cccccccccccccccc runs production now' "$T/out" && ! grep -q 'start-recovery' "$LOG" \
  && ok "drill of a recovered host: refused before DRS is called" || bad "drill of a recovered host (rc=$RC)"
reset "$(jq -c '.live_recovery="i-0cccccccccccccccc"' <<<"$ONBOARDED")"; EXTRA_ENV="$DRS_ENV CONFIRM=yes" run drs-test.sh recovery
[[ $RC -ne 0 ]] && grep -q 'Set CONFIRM_REPLACE=yes' "$T/out" && ! grep -q 'start-recovery' "$LOG" \
  && ok "second recovery: refused without CONFIRM_REPLACE" || bad "second recovery unconfirmed (rc=$RC)"
reset "$(jq -c '.live_recovery="i-0cccccccccccccccc"' <<<"$ONBOARDED")"
EXTRA_ENV="$DRS_ENV CONFIRM=yes CONFIRM_REPLACE=yes" run drs-test.sh recovery
[[ $RC -eq 0 ]] && grep -q 'start-recovery --no-is-drill' "$LOG" && grep -q 'will terminate i-0cccccccccccccccc' "$T/out" \
  && ok "second recovery with CONFIRM_REPLACE=yes: started, says what DRS terminates" || bad "second recovery confirmed (rc=$RC)"
reset "$(jq -c '.errors={"drs describe-recovery-instances":"ThrottlingException"}' <<<"$ONBOARDED")"
EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && ! grep -q 'start-recovery' "$LOG" && ok "recovery-instance check unreadable: nothing started" \
  || bad "unreadable recovery-instance check (rc=$RC)"
reset "$(jq -c '.runs=[{"action":"FSxN attach LUNs","status":"IN_PROGRESS"}]' <<<"$ONBOARDED")"; EXTRA_ENV="$DRS_ENV" run drs-test.sh drill
[[ $RC -ne 0 ]] && grep -q 'did not finish in time' "$T/out" && ok "post-launch that never finishes: rc $RC" \
  || bad "post-launch never finishes (rc=$RC)"
reset "$(jq -c '.runs=[{"action":"FSxN attach LUNs","status":"FAILED"}]' <<<"$ONBOARDED")"
run onboard.sh "${ARGS[@]}" --drill
[[ $RC -ne 0 ]] && ! grep -qi 'onboarded' <(tail -n 3 "$T/out") && ok "onboard.sh --drill fails with the drill" \
  || bad "onboard --drill after a failed drill (rc=$RC)"
rm -f "$T/bin/sleep"

# M-5: drs-test.sh settings finds the host record under the upper-case short key for any DRS_FSXN_HOST spelling
for h in app01 App01.corp.example.com APP01; do
  reset "$ONBOARDED"; EXTRA_ENV="DRS_FSXN_HOST=$h DRS_FSXN_SRC=$INST" run drs-test.sh settings '{"allowFenceStop":true}'
  [[ $RC -eq 0 ]] && grep -q '^ssm get-parameter --name /drs-fsxn/host/APP01 ' "$LOG" \
    && ok "drs-test.sh settings with DRS_FSXN_HOST=$h reads host/APP01" || bad "settings $h (rc=$RC)"
done

# F-2: the fencing host tag is set by onboard, idempotently, upper-case
reset "${ONBOARDED/\"tag\":\"APP01\",/}"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 && $(grep -c '^ec2 create-tags' "$LOG") -eq 1 ]] \
  && grep -q "^ec2 create-tags --resources $INST --tags Key=drs-fsxn:host,Value=APP01\$" "$LOG" && [[ "$(jq -r .tag "$STATE")" == APP01 ]] \
  && ok "tag missing: create-tags sets drs-fsxn:host" || bad "tag missing (rc=$RC)"
: >"$LOG"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && ! grep -q '^ec2 create-tags' "$LOG" && grep -q 'already set' "$T/out" \
  && ok "tag equal: skipped with a message, no create-tags" || bad "tag equal (rc=$RC)"
reset "$(jq -c '.tag = "OLDNAME"' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 && $(grep -c '^ec2 create-tags' "$LOG") -eq 1 && "$(jq -r .tag "$STATE")" == APP01 ]] && grep -q 'was OLDNAME' "$T/out" \
  && ok "tag different: updated" || bad "tag different (rc=$RC)"
reset "${ONBOARDED/\"tag\":\"APP01\",/}"; run onboard.sh --instance-id "$INST" --hostname app01 --iqn "$IQN"
[[ "$(jq -r .tag "$STATE")" == APP01 ]] && ok "tag value is upper-case for a lower-case --hostname" || bad "tag case (rc=$RC, $(jq -r .tag "$STATE"))"
reset "${FRESH/MULTI_AZ_1/SINGLE_AZ_1}"; run onboard.sh "${ARGS[@]}"
! grep -q '^ec2 create-tags' "$LOG" && ok "preflight fail: no tag is set" || bad "tag set despite preflight fail"

# Source server without an awsInstanceID hint: accurate message, no mutation
reset "$(jq -c '.server_iid = ""' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && no_mutations && grep -q 'no awsInstanceID hint' "$T/out" && ! grep -qi 'ambiguous' "$T/out" \
  && ok "source server without awsInstanceID: accurate message" || bad "no awsInstanceID (rc=$RC)"

# #76: one session per LIF is reported (warn, not fail) and the disk report association is started once
reset "$(jq -c '.sessions="1,1"' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 ]] && grep -q 'iscsi_sessions *WARN.*expects 2' "$T/out" && ok "preflight warns on 1 session per LIF" || bad "sessions warn (rc=$RC)"
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
grep -q '^ssm start-associations-once --association-ids' "$LOG" && ok "onboard.sh starts the DiskReport association once" || bad "association not started (rc=$RC)"

# F-1: preflight against realistic ONTAP shapes (igroup by initiator, lun-maps by igroup name, no initiators in maps)
reset "$(jq -c '.cg_vols = ["data", "log"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 ]] && grep -q 'igroup_luns *PASS *2 LUN' "$T/out" && grep -q 'consistency_group *PASS *cg_app01' "$T/out" \
  && grep -q 'lif_reachable *PASS' "$T/out" && ! grep -q 'unverified' "$T/out" \
  && grep -q '"initiators.name":"iqn[^"]*"' "$LOG.ontap" && grep -q '"igroup.name":"ig_app01"' "$LOG.ontap" && ! grep -q 'igroup.initiators' "$LOG.ontap" \
  && [[ $(grep -c 'lambda invoke.*preflight_facts' "$LOG") -eq 1 && $(grep -c 'lambda invoke.*ontap_get' "$LOG") -eq 0 ]] \
  && ok "preflight: LUNs, consistency group and LIFs found with real ONTAP shapes" || bad "preflight facts (rc=$RC)"
reset "$(jq -c '.ontap_fail = ["lun-maps"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 ]] && grep -q 'could not read luns: OntapError' "$T/out" && grep -q 'igroup_luns *WARN' "$T/out" \
  && grep -q 'check(s) unverified' "$T/out" && ok "preflight: failed ONTAP call is logged, fact unknown, warns" || bad "preflight failure (rc=$RC)"
reset "$(jq -c '.errors = {"lambda invoke": "simulated"}' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 ]] && grep -q 'preflight_facts failed' "$T/out" && grep -q 'igroup_luns *WARN' "$T/out" && grep -q 'lif_reachable *WARN' "$T/out" \
  && ok "preflight: failed preflight_facts call leaves every ONTAP fact unknown (warn)" || bad "preflight_facts call failure (rc=$RC)"
reset "$(jq -c '.no_igroup = true' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 1 ]] && grep -q 'igroup_luns *FAIL' "$T/out" && ok "preflight: no igroup for the IQN fails igroup_luns" || bad "no igroup (rc=$RC)"
reset "$(jq -c '.ontap_fail = ["interfaces"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
grep -q 'lif_reachable *WARN' "$T/out" && ! grep -q 'Test-NetConnection' "$STATE" && ok "preflight: LIF lookup failure leaves reachability unknown" || bad "lif failure"
# #328: two SSM commands in all (the four guest facts in one, every LIF in the other)
reset "$ONBOARDED"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 && $(jq '.cmds | length' "$STATE") -eq 2 ]] && grep -q 'mpio_claimed *PASS' "$T/out" \
  && grep -q 'iscsi_sessions *PASS' "$T/out" && grep -q 'lif_reachable *PASS *2 LIF' "$T/out" \
  && ok "preflight: guest facts and LIF reachability in two SSM commands" || bad "two commands (rc=$RC, $(jq '.cmds | length' "$STATE"))"
reset "$(jq -c '.guest_facts = {"iqn": null}' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --iqn "$IQN"
grep -q 'host_iqn *WARN' "$T/out" && grep -q 'mpio_claimed *PASS' "$T/out" \
  && ok "preflight: an unreadable guest fact is unknown, the others still count" || bad "one guest fact unreadable"
reset "$(jq -c '.lif_reachable = false' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -ne 0 ]] && grep -q 'lif_reachable *FAIL' "$T/out" && ok "preflight: an unreachable LIF fails" || bad "unreachable LIF (rc=$RC)"
reset "$(jq -c '.cg_vols = ["data", "log"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --cg cg_app01
grep -q 'consistency_group *PASS *cg_app01' "$T/out" && grep -q 'consistency-groups' "$LOG.ontap" && ok "preflight: explicit --cg is looked up and passes when it covers the volumes" || bad "preflight --cg"
# M-6: an unknown --cg fails; a CG covering only some of the volumes fails (explicit or discovered)
reset "$ONBOARDED"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --cg cg_manual
[[ $RC -eq 1 ]] && grep -q 'consistency_group *FAIL.*cg_manual.*not found' "$T/out" && ok "preflight: unknown --cg fails" || bad "unknown --cg (rc=$RC)"
reset "$(jq -c '.cg_vols = ["data"] | .lun_vols = ["data", "log"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 1 ]] && grep -q 'consistency_group *FAIL' "$T/out" && ok "preflight: discovered CG covering a subset of the volumes is not accepted" || bad "subset CG (rc=$RC)"
reset "$(jq -c '.cg_vols = ["data"] | .lun_vols = ["data", "log"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --cg cg_app01
[[ $RC -eq 1 ]] && grep -q 'consistency_group *FAIL.*app01_log' "$T/out" && ok "preflight: explicit --cg covering a subset fails" || bad "subset explicit CG (rc=$RC)"
# M-6: --svm (or the Terraform output svm_name) scopes igroup, lun-map, CG and LIF queries
reset "$ONBOARDED"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa --svm svmx
[[ $RC -eq 0 && $(grep -c '"svm.name":"svmx"' "$LOG.ontap") -eq 4 ]] && ok "preflight --svm: svm.name in igroup, lun-map, CG and LIF queries" || bad "--svm scoping (rc=$RC, $(grep -c '"svm.name":"svmx"' "$LOG.ontap"))"
reset "$ONBOARDED"; EXTRA_ENV="FAKE_TF_SVM=1" run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 && $(grep -c '"svm.name":"svm1"' "$LOG.ontap") -eq 4 ]] && ok "preflight: svm_name Terraform output is the default SVM" || bad "svm default (rc=$RC)"
reset "$ONBOARDED"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 && $(grep -c '"svm.name":"svm_cfg"' "$LOG.ontap") -eq 4 ]] && ! grep -q 'svm.name' "$LOG" \
  && ok "preflight: no --svm and no Terraform output: the Lambda scopes to its configured SVM" || bad "configured SVM default (rc=$RC)"

# Invalid LIF addresses never reach PowerShell
reset "$(jq -c '.lif_addrs = ["198.51.100.10", "1.2.3.4; Remove-Item C:\\", "256.1.1.1"]' <<<"$ONBOARDED")"; run preflight.sh "$INST" --fsx-id fs-0aaaaaaaaaaaaaaaa
[[ $RC -eq 0 ]] && grep -q 'invalid iSCSI LIF address' "$T/out" && ! jq -r '.cmds[]' "$STATE" | grep -q 'Remove-Item\|256\.1' \
  && [[ $(jq -r '.cmds[]' "$STATE" | grep -c Test-NetConnection) -eq 1 ]] && grep -q 'lif_reachable *PASS *1 LIF' "$T/out" \
  && ok "invalid LIF addresses dropped with a warning, only the valid one tested" || bad "lif validation (rc=$RC)"

# Fix round 1 / finding 1: a server with the same hostname but another instance id is ambiguous
reset "$(jq -c '.server_iid = "i-0cccccccccccccccc"' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && no_mutations && grep -q 'i-0cccccccccccccccc' "$T/out" && grep -q "$INST" "$T/out" && grep -qi ambiguous "$T/out" \
  && ok "same hostname, other instance id: aborts (rc=$RC) before any mutating call" || bad "ambiguous hostname (rc=$RC)"

# Finding 2: replication settings are enforced even when the agent install is skipped
reset "$(jq -c '.repl = {stagingAreaSubnetId:"subnet-0cccccccccccccccc",dataPlaneRouting:"PUBLIC_IP",createPublicIP:true,autoReplicateNewDisks:true}' <<<"$ONBOARDED")"
run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 && $(grep -cE "$MUTATING" "$LOG") -eq 1 && $(grep -c '^drs update-replication-configuration' "$LOG") -eq 1 ]] \
  && ! grep -q AwsReplicationWindowsInstaller "$LOG" && grep -q 'update-replication-configuration .*subnet-0aaaaaaaaaaaaaaaa.*PRIVATE_IP.*--no-auto-replicate-new-disks' "$LOG" \
  && ok "agent present, replication settings differ: one update-replication-configuration, no install" || bad "replication fix (rc=$RC)"
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && grep -q '^drs get-replication-configuration' "$LOG" && ! grep -q '^drs update-replication-configuration' "$LOG" \
  && ok "replication settings already correct: read, no update" || bad "replication already correct (rc=$RC)"
# #112: the staging tag that lets lab-down find DRS's resources is added, keeping the server's other tags
reset "$(jq -c '.repl.stagingAreaTags = {team:"dr"}' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 && $(grep -c '^drs update-replication-configuration' "$LOG") -eq 1 ]] \
  && grep -q 'update-replication-configuration .*--staging-area-tags {"team":"dr","drs-fsxn:deployment":"drs-fsxn"}' "$LOG" \
  && ok "#112 staging tag added next to the server's own tags" || bad "#112 staging tag (rc=$RC)"

# Issue 131: DRS adopts disks attached after the agent install while autoReplicateNewDisks is on, which replicated 20 iSCSI LUNs in the
# lab. Everything else is right here and only that flag is on: the server must still be fixed (an early return would leave it exposed).
reset "$(jq -c '.repl.autoReplicateNewDisks = true' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 && $(grep -c '^drs update-replication-configuration' "$LOG") -eq 1 ]] && grep -q 'update-replication-configuration .*--no-auto-replicate-new-disks' "$LOG" \
  && ! grep -q AwsReplicationWindowsInstaller "$LOG" && [[ "$(jq -r '.repl.autoReplicateNewDisks' "$STATE")" == "false" ]] \
  && ok "only autoReplicateNewDisks wrong: one update turns it off, no agent install" || bad "autoReplicateNewDisks not enforced (rc=$RC)"
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && ! grep -q '^drs update-replication-configuration' "$LOG" \
  && ok "autoReplicateNewDisks already off: no update" || bad "autoReplicateNewDisks already off (rc=$RC)"

# Finding 3: generic HOST/SRC from the environment are ignored (Terraform default stays)
reset "$ONBOARDED"; EXTRA_ENV="FAKE_TF_LAB=1 HOST=wrongname SRC=i-0dddddddddddddddd" run configure-drs.sh
[[ $RC -eq 0 ]] && ! grep -q 'i-0dddddddddddddddd' "$LOG" && ok "configure-drs.sh ignores exported HOST/SRC" || bad "configure-drs HOST env (rc=$RC)"
reset "$ONBOARDED"; EXTRA_ENV="FAKE_TF_LAB=1 HOST=wrongname SRC=i-0dddddddddddddddd" run drs-test.sh drill
[[ $RC -eq 0 ]] && grep -q 'start-recovery --is-drill --source-servers sourceServerID=s-0123456789abcdef0' "$LOG" \
  && ok "drs-test.sh ignores exported HOST" || bad "drs-test HOST env (rc=$RC)"
reset "$FRESH"; EXTRA_ENV="FAKE_TF_LAB=1 HOST=wrongname SRC=i-0dddddddddddddddd" run install-drs-agent.sh
[[ $RC -eq 0 ]] && grep -q "ssm send-command --instance-ids $INST" "$LOG" && ok "install-drs-agent.sh ignores exported HOST/SRC" \
  || bad "install HOST env (rc=$RC)"

# Allowlist: every aws "service operation" any onboard.sh run (incl. preflight, install-drs-agent, configure-drs,
# --drill) may make. Anything outside this set (ec2 reboot/terminate, drs terminate/delete, lambda delete, ...)
# fails the test. ssm send-command is allowed only because the agent installer and preflight's read-only
# ONTAP queries use it.
# (p) progress record <prefix>/onboarding/<HOST>: steps in order, done/failed with the step, best effort
puts() { jq -c '[(.puts // [])[] | {name, v: (.value | fromjson)}]' "$STATE"; }
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
P="$(puts)"
if [[ $RC -eq 0 ]] && jq -e 'length > 0 and all(.name == "/drs-fsxn/onboarding/APP01")
    and ([.[].v.step] | . == sort) and ([.[].v.step] | unique) == [1,2,3,4]
    and (last.v.status == "done") and any(.v.preflight.result != null) and all(.v.v == 1)
    and (first.v.startedAt as $s | all(.v.startedAt == $s))' <<<"$P" >/dev/null
then ok "progress: steps 1-4 in order, done, preflight summary, same startedAt"; else bad "progress record on success: $P"; fi
jq -e '[(.puts // [])[] | .value | utf8bytelength] | all(. < 4096)' "$STATE" >/dev/null && ok "progress: every record < 4096 bytes" || bad "progress size"
reset "${FRESH/MULTI_AZ_1/SINGLE_AZ_1}"; run onboard.sh "${ARGS[@]}"
jq -e 'last.v.status == "failed" and last.v.step == 1 and (last.v.error | length > 0) and last.v.preflight.result == "fail"' <<<"$(puts)" >/dev/null \
  && no_mutations && ok "progress: preflight FAIL recorded as failed at step 1" || bad "progress on preflight fail: $(puts)"
reset "$(jq -c '.errors = {"drs update-launch-configuration": "AccessDenied"}' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && jq -e 'last.v.status == "failed" and last.v.step == 4' <<<"$(puts)" >/dev/null \
  && ok "progress: failure in step 4 recorded as failed at step 4" || bad "progress on step 4 failure (rc=$RC): $(puts)"
reset "$FRESH"; run onboard.sh "${ARGS[@]}"; RC_A=$RC
reset "$(jq -c '.errors = {"ssm put-parameter": "AccessDenied"}' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq $RC_A && $RC -eq 0 ]] && grep -q 'progress record not written' "$T/out" && ok "progress: put failure does not change the result" || bad "put failure (rc=$RC vs $RC_A)"
reset "${ONBOARDED/\"tag\":\"APP01\",/}"; run onboard.sh --instance-id "$INST" --hostname app01 --iqn "$IQN"
jq -e 'length > 0 and all(.name == "/drs-fsxn/onboarding/APP01")' <<<"$(puts)" >/dev/null && ok "progress: lower-case hostname uses the upper-case key" || bad "progress key case: $(puts)"

# --boot-login (#153): conversion runs, verifies its summary, then the host record gets bootLogin
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}" --boot-login
[[ $RC -eq 0 ]] && jq -e '.cmds | any(. == "document:drs-fsxn-SourceBootLogin")' "$STATE" >/dev/null \
  && grep -q 'register_source' "$LOG" && grep -q '"bootLogin":true' "$LOG" \
  && ok "--boot-login converts the source and sets bootLogin in the host record" || bad "--boot-login (rc=$RC)"
reset "$(jq -c '.bootlogin = {"instanceId":"i-0123456789abcdef0","persistentLeft":1,"taskRegistered":true,"connections":4}' <<<"$ONBOARDED")"
run onboard.sh "${ARGS[@]}" --boot-login
[[ $RC -ne 0 ]] && grep -q 'did not verify' "$T/out" && ! grep -q 'register_source' "$LOG" \
  && ok "--boot-login stops before the host record when saved logins are left" || bad "--boot-login verify failure (rc=$RC)"
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}" --verify-reboot
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "--verify-reboot without --boot-login is refused before any aws call" || bad "--verify-reboot alone (rc=$RC)"
reset "$ONBOARDED"; run onboard.sh "${ARGS[@]}"
! jq -e '.cmds | any(. == "document:drs-fsxn-SourceBootLogin")' "$STATE" >/dev/null && ok "no --boot-login: source left as it is" || bad "boot login ran without the flag"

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
# --- #180 locked snapshot ladder (step 3)
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
pl="$(grep -m1 'lambda invoke.*ensure_ladder' "$LOG")"
[[ $RC -eq 0 && -n "$pl" ]] && grep -q '"schedule":"hourly","count":24,"retentionHours":24' <<<"$pl" \
  && grep -q '"schedule":"daily","count":7,"retentionHours":168' <<<"$pl" && grep -q '"hostname":"APP01"' <<<"$pl" \
  && (( $(line_of 'lambda invoke.*register_source') < $(line_of 'lambda invoke.*ensure_ladder') )) \
  && ok "default ladder sent after register_source" || bad "default ladder (rc=$RC)"
grep -q 'fsx tag-resource --resource-arn arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/fsvol-0aaaaaaaaaaaaaaa1 --tags Key=drs-fsxn:protect,Value=true' "$LOG" \
  && ! grep -q 'tag-resource.*fsvol-0aaaaaaaaaaaaaaa[29]' "$LOG" \
  && ok "tags only the host's FSx volumes drs-fsxn:protect=true" || bad "volume tags"
: >"$LOG"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && ! grep -q 'fsx tag-resource' "$LOG" && ok "rerun: volumes already tagged, no tag-resource" || bad "tag rerun (rc=$RC)"
reset "$FRESH"; run onboard.sh "${ARGS[@]}" --ladder "5min:12:1"
grep -q '"schedule":"5min","count":12,"retentionHours":1' "$LOG" && ! grep -q '"schedule":"daily"' "$LOG" \
  && ok "--ladder overrides the schedules" || bad "--ladder (rc=$RC)"
reset "$FRESH"; run onboard.sh "${ARGS[@]}" --no-ladder
[[ $RC -eq 0 ]] && ! grep -q 'ensure_ladder' "$LOG" && grep -q 'fsx tag-resource.*fsvol-0aaaaaaaaaaaaaaa1' "$LOG" \
  && ok "--no-ladder skips the ladder, still tags the volume for AWS Backup" || bad "--no-ladder (rc=$RC)"
reset "$(jq -c '.ladder_error="retention 168 h for daily exceeds lock_max_hours (3 h)"' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && grep -q 'exceeds lock_max_hours' "$T/out" && ! grep -q 'drs update-launch-configuration' "$LOG" \
  && jq -e '[.puts[] | .value | fromjson] | last | .status == "failed" and .stepName == "ladder"' "$STATE" >/dev/null \
  && ok "ensure_ladder error stops onboarding before step 4, progress failed" || bad "ladder error (rc=$RC)"
# #222: the reason reaches the progress record (die ran in a command substitution, so LAST_ERR was lost)
jq -e '[.puts[] | .value | fromjson] | last | .error | test("exceeds lock_max_hours")' "$STATE" >/dev/null \
  && ok "the ladder error's reason is in the progress record" \
  || bad "ladder error reason: $(jq -c '[.puts[] | .value | fromjson] | last | .error' "$STATE")"

# --- #196: ONTAP cannot lock snapshots on consistency-group members, so the ladder needs one volume, no CG
TWO="$(jq -c '.lun_vols = ["data", "log"] | .cg_vols = ["data", "log"]' <<<"$FRESH")"
reset "$TWO"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && grep -q 'one volume' "$T/out" && grep -q 'app01_log' "$T/out" && grep -q -- '--cg cg_app01' "$T/out" \
  && no_mutations && ! grep -q 'ensure_ladder' "$LOG" \
  && ! grep -q 'fsx tag-resource' "$LOG" && ok "ladder for a host whose LUNs span volumes: refused before any change" || bad "multi-volume ladder (rc=$RC)"
reset "$FRESH"; run onboard.sh "${ARGS[@]}" --cg cg_app01
[[ $RC -ne 0 ]] && grep -q 'consistency group' "$T/out" && no_mutations && ! grep -q 'ensure_ladder' "$LOG" \
  && ok "ladder with --cg: refused before any change" || bad "ladder with --cg (rc=$RC)"
reset "$TWO"; run onboard.sh "${ARGS[@]}" --cg cg_app01 --no-ladder --settings '{"snapshotSelection":"latest"}'
[[ $RC -eq 0 ]] && ! grep -q 'ensure_ladder' "$LOG" && grep -q 'fsx tag-resource.*fsvol-0aaaaaaaaaaaaaaa1' "$LOG" \
  && grep -q 'fsx tag-resource.*fsvol-0aaaaaaaaaaaaaaa2' "$LOG" && ! grep -q 'tag-resource.*fsvol-0aaaaaaaaaaaaaaa9' "$LOG" \
  && ok "multi-volume host with --no-ladder: both volumes tagged for AWS Backup" || bad "multi-volume --no-ladder (rc=$RC)"

# #222: a one-volume host whose volume is in a consistency group found by preflight (no --cg): refused up front,
# not by ensure_ladder after the agent, tag and record steps
reset "$(jq -c '.cg_vols = ["data"]' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && grep -q 'consistency group cg_app01' "$T/out" && no_mutations && ! grep -q 'ensure_ladder' "$LOG" \
  && ok "one volume in a discovered consistency group: refused before any change" || bad "discovered CG (rc=$RC)"
reset "$(jq -c '.cg_vols = ["data"]' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}" --no-ladder
[[ $RC -eq 0 ]] && ! grep -q 'ensure_ladder' "$LOG" && ok "one volume in a consistency group with --no-ladder: onboards" \
  || bad "discovered CG --no-ladder (rc=$RC)"

# #222: the AWS Backup tag goes on the host's volume on the Lambda's SVM, never a same-named volume in another SVM
reset "$(jq -c '.other_svm_volume = true' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && grep -q 'fsx tag-resource.*fsvol-0aaaaaaaaaaaaaaa1' "$LOG" && ! grep -q 'tag-resource.*fsvol-0aaaaaaaaaaaaaaa8' "$LOG" \
  && ok "same volume name in another SVM: not tagged" || bad "other SVM volume (rc=$RC)"
reset "$(jq -c '.configured_svm = "svm_gone"' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && grep -q 'svm_gone' "$T/out" && no_mutations && ok "the Lambda's SVM not on the file system: refused before any change" \
  || bad "unknown SVM (rc=$RC)"
reset "$(jq -c '.facts_without_svm = true | .svms = [{"StorageVirtualMachineId":"svm-0aaaaaaaaaaaaaaaa","Name":"svm_cfg"}]' <<<"$FRESH")"
run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && grep -q 'fsx tag-resource.*fsvol-0aaaaaaaaaaaaaaa1' "$LOG" \
  && ok "older Lambda without .svm, one SVM on the file system: uses it" || bad "facts without svm (rc=$RC)"

reset "$(jq -c '.ontap_fail = ["lun-maps"]' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -ne 0 ]] && grep -q "could not read the host's volumes" "$T/out" && no_mutations \
  && jq -e '[.puts[] | .value | fromjson] | last | .status == "failed" and (.error | test("volumes"))' "$STATE" >/dev/null \
  && ok "volumes unknown: refused before any change, progress names the cause" || bad "volumes unknown (rc=$RC)"
reset "$TWO"; run onboard.sh "${ARGS[@]}" --no-ladder --settings '{"snapshotSelection":"latest"}'
[[ $RC -ne 0 ]] && grep -q 'consistency group' "$T/out" && grep -q -- '--cg cg_app01' "$T/out" && no_mutations \
  && ok "multi-volume host without --cg: refused before any change (G-09)" || bad "multi-volume without --cg (rc=$RC)"
reset "$TWO"; run onboard.sh "${ARGS[@]}" --no-ladder --cg cg_app01
[[ $RC -ne 0 ]] && grep -q 'snapshotSelection=latest' "$T/out" && no_mutations \
  && ok "multi-volume host not on latest: refused before any change" || bad "multi-volume not latest (rc=$RC)"
reset "$(jq -c '.lun_vols = ["data", "log"] | .cg_vols = ["data", "log"] | .record.snapshotSelection = "latest"
  | .record.consistencyGroup = "cg_app01"' <<<"$ONBOARDED")"; run onboard.sh "${ARGS[@]}" --no-ladder
[[ $RC -eq 0 ]] && ! grep -q 'ensure_ladder' "$LOG" \
  && ok "multi-volume host whose stored record has the CG and latest: onboards with --no-ladder" || bad "stored CG and latest (rc=$RC)"

# #125 phase 3: several file systems in the registry (<deployment prefix>/backends); the script names one
REG='{"default":{"ontapHost":"198.51.100.10","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:a","svm":"svm1","paramPrefix":"/drs-fsxn","fsxId":"fs-0aaaaaaaaaaaaaaaa"},"secondary":{"ontapHost":"198.51.100.20","secretArn":"arn:aws:secretsmanager:us-east-1:123456789012:secret:b","svm":"svm2","paramPrefix":"/drs-fsxn-secondary","fsxId":"fs-0bbbbbbbbbbbbbbbb"}}'
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}" --backend secondary
if [[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"preflight_facts".*"backend":"secondary"' "$LOG" \
   && grep -q 'lambda invoke .*"action":"register_source".*"backend":"secondary"' "$LOG" \
   && grep -q '^ssm get-parameter --name /drs-fsxn-secondary/host/APP01' "$LOG" \
   && grep -q '^ssm put-parameter --name /drs-fsxn-secondary/onboarding/APP01' "$LOG" \
   && ! grep -q '^ssm put-parameter --name /drs-fsxn/onboarding/' "$LOG" \
   && grep -q "^ssm list-associations .*drs-fsxn-DiskReport" "$LOG"
then ok "--backend secondary: requests name it, records under its prefix, DiskReport of the deployment"
else bad "--backend secondary (rc=$RC)"; fi
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 1 ]] && grep -q 'default, secondary' "$T/out" && grep -q -- '--backend' "$T/out" && no_mutations \
  && ! grep -q 'put-parameter' "$LOG" \
  && ok "several file systems, none named (Terraform fsx id is not a choice): refused before any change" \
  || bad "onboard refuses (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$FRESH")"; run onboard.sh "${ARGS[@]}" --fsx-id fs-0bbbbbbbbbbbbbbbb
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"register_source".*"backend":"secondary"' "$LOG" \
  && ok "--fsx-id selects the file system's backend" || bad "--fsx-id selects (rc=$RC)"
reset "$(jq -c '.registry_error = "An error occurred (AccessDeniedException) when calling the GetParameter operation"' <<<"$FRESH")"
run onboard.sh "${ARGS[@]}"
[[ $RC -eq 1 ]] && grep -q 'ssm:GetParameter' "$T/out" && no_mutations && ! grep -q 'put-parameter' "$LOG" \
  && ok "registry unreadable: refused before any change" || bad "registry unreadable (rc=$RC)"
# #242: with a backend chosen, the Terraform svm_name (the primary's SVM) is no SVM override: the backend's SVM is
# used (lab run 10: backend test on svm_test was read from svm_drs and onboarding failed "no LUNs mapped")
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$FRESH")"; EXTRA_ENV="FAKE_TF_SVM=1" run onboard.sh "${ARGS[@]}" --backend secondary
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"preflight_facts".*"backend":"secondary"' "$LOG" \
  && ! grep -q 'lambda invoke .*"action":"preflight_facts".*"svm":"svm1"' "$LOG" \
  && ok "--backend: the Terraform svm_name is not sent as the SVM" || bad "backend with Terraform svm_name (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="FAKE_TF_SVM=1" run preflight.sh "$INST" --fsx-id fs-0bbbbbbbbbbbbbbbb --backend secondary --svm svm2
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"preflight_facts".*"svm":"svm2".*"backend":"secondary"' "$LOG" \
  && ok "preflight --backend with --svm: sent (the Lambda checks it is the backend's)" || bad "backend with explicit SVM (rc=$RC)"
check_usage "--backend with an invalid name" "${ARGS[@]}" --backend 'Bad Name'
reset "$FRESH"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && ! grep -q '"backend"' "$LOG" && ok "single form: no backend in any request" || bad "single form backend (rc=$RC)"

# #125 phase 3: drs-test.sh names the file system where the Lambda cannot route by instance
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh --backend secondary inspect
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"inspect","backend":"secondary"}' "$LOG" \
  && ok "drs-test.sh --backend secondary inspect names it" || bad "drs-test --backend inspect (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh inspect
[[ $RC -eq 1 ]] && grep -q 'default, secondary' "$T/out" && ! grep -q '^lambda invoke' "$LOG" \
  && ok "drs-test.sh inspect, several file systems and none named: refused" || bad "drs-test inspect refuses (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh inspect i-0bbbbbbbbbbbbbbbb
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"inspect","instanceId":"i-0bbbbbbbbbbbbbbbb"}' "$LOG" \
  && ! grep -q 'get-parameter --name /drs-fsxn/backends' "$LOG" \
  && ok "drs-test.sh inspect <instance>: the Lambda routes by instance, no name needed" || bad "drs-test inspect instance (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"
EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh --backend secondary settings '{"allowFenceStop":true}'
[[ $RC -eq 0 ]] && grep -q '^ssm get-parameter --name /drs-fsxn-secondary/host/APP01 ' "$LOG" \
  && grep -q 'lambda invoke .*"action":"register_source".*"backend":"secondary"' "$LOG" \
  && ok "drs-test.sh --backend secondary settings: its prefix and name" || bad "drs-test settings backend (rc=$RC)"
# review #125 phase 3: a name left in the environment must never override the Lambda's routing by instance (a wrong
# name would make terminate's inspect read another file system, see no clones and report success)
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"
EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST DRS_FSXN_BACKEND=secondary" run drs-test.sh inspect i-0bbbbbbbbbbbbbbbb
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"inspect","instanceId":"i-0bbbbbbbbbbbbbbbb"}' "$LOG" && ! grep -q '"backend"' "$LOG" \
  && ok "drs-test.sh inspect <instance> with DRS_FSXN_BACKEND set: no backend sent" || bad "inspect instance with env backend (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"
EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST DRS_FSXN_BACKEND=secondary" run drs-test.sh terminate i-0bbbbbbbbbbbbbbbb
grep -q 'lambda invoke .*"action":"inspect","instanceId":"i-0bbbbbbbbbbbbbbbb"' "$LOG" && ! grep -q '"backend"' "$LOG" \
  && ok "drs-test.sh terminate with DRS_FSXN_BACKEND set: its inspect sends no backend" || bad "terminate with env backend (rc=$RC)"
# deferred minor (#125 phase 3): the lab's primary host (no DRS_FSXN_HOST) takes its file system from host_backends,
# so settings and inspect work in a lab with several file systems without --backend
HBL='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn"}}'
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="FAKE_TF_LAB=1 FAKE_TF_HOST_BACKENDS=$HBL" run drs-test.sh inspect
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"inspect","backend":"default"}' "$LOG" \
  && ok "drs-test.sh inspect for the lab's primary host: its file system from host_backends" || bad "drs-test primary inspect (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="FAKE_TF_LAB=1 FAKE_TF_HOST_BACKENDS=$HBL" run drs-test.sh settings '{"allowFenceStop":true}'
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"register_source".*"backend":"default"' "$LOG" \
  && ok "drs-test.sh settings for the lab's primary host: its file system from host_backends" || bad "drs-test primary settings (rc=$RC)"
reset "$(jq -c --argjson r "$REG" '.registry = $r' <<<"$ONBOARDED")"; EXTRA_ENV="FAKE_TF_LAB=1 FAKE_TF_HOST_BACKENDS=$HBL DRS_FSXN_BACKEND=secondary" run drs-test.sh inspect
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"inspect","backend":"secondary"}' "$LOG" \
  && ok "drs-test.sh: DRS_FSXN_BACKEND beats the primary host's host_backends" || bad "drs-test primary env backend (rc=$RC)"
reset "$ONBOARDED"; EXTRA_ENV="DRS_FSXN_HOST=APP01 DRS_FSXN_SRC=$INST" run drs-test.sh --backend 'Bad Name' inspect
[[ $RC -ne 0 ]] && ! grep -q '^lambda invoke' "$LOG" && ok "drs-test.sh invalid --backend: refused" || bad "drs-test bad backend (rc=$RC)"

# --- #252: a re-onboarding describes the host as it is now. A stored consistencyGroup that the host's volumes are no
# longer in, with no --cg, is dropped (a drill would look for the group and fail closed); anything else keeps it.
STALE="$(jq -c '.record.consistencyGroup = "cg_app01"' <<<"$ONBOARDED")"   # one volume, in no group (cg_vols [])
reset "$STALE"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"register_source".*"drop":\["consistencyGroup"\]' "$LOG" \
  && jq -e '.record | has("consistencyGroup") | not' "$STATE" >/dev/null && jq -e '.record.volumes == {"DATA":"D"}' "$STATE" >/dev/null \
  && grep -q 'dropping consistencyGroup cg_app01' "$T/out" \
  && ok "re-onboard: a stale consistencyGroup is dropped, the rest kept" || bad "stale cg drop (rc=$RC)"
: >"$LOG"; run onboard.sh "${ARGS[@]}"
[[ $RC -eq 0 ]] && no_mutations && ok "re-onboard after the drop: nothing changes" || bad "rerun after drop (rc=$RC)"
reset "$(jq -c '.cg_vols = ["data"]' <<<"$STALE")"; run onboard.sh "${ARGS[@]}" --no-ladder
[[ $RC -eq 0 ]] && ! grep -q '"drop"' "$LOG" && jq -e '.record.consistencyGroup == "cg_app01"' "$STATE" >/dev/null \
  && ok "re-onboard: a group the volume is still in is kept" || bad "cg still on ONTAP (rc=$RC)"
reset "$(jq -c '.ontap_fail = ["consistency-groups"]' <<<"$STALE")"; run onboard.sh "${ARGS[@]}"
! grep -q '"drop"' "$LOG" && jq -e '.record.consistencyGroup == "cg_app01"' "$STATE" >/dev/null \
  && ok "re-onboard: an unreadable group list drops nothing" || bad "cg read failed (rc=$RC)"
reset "$STALE"; run onboard.sh "${ARGS[@]}" --no-ladder --settings '{"consistencyGroup":"cg_app01"}'
[[ $RC -eq 0 ]] && ! grep -q '"drop"' "$LOG" && ok "re-onboard: a group given in --settings is not dropped" \
  || bad "cg in settings (rc=$RC)"
reset "$(jq -c '.lun_vols = ["data", "log"] | .cg_vols = [] | .record.consistencyGroup = "cg_app01" | .record.snapshotSelection = "latest"' <<<"$ONBOARDED")"
run onboard.sh "${ARGS[@]}" --no-ladder
[[ $RC -ne 0 ]] && grep -q 'consistency_group *FAIL' "$T/out" && no_mutations \
  && ok "re-onboard: a multi-volume host whose group is gone is refused (preflight), not registered" || bad "multi-volume stale cg (rc=$RC)"

unexpected=$(sort -u "$T/onboard_ops" | grep -vxF "$ONBOARD_ALLOWED_OPS")
if [[ -s "$T/onboard_ops" && -z "$unexpected" ]]; then ok "onboard.sh only made allowlisted aws operations"
else echo "FAIL onboard.sh made aws operations outside the allowlist: ${unexpected:-<none recorded>}"; fail=1; fi
# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
exit $fail
