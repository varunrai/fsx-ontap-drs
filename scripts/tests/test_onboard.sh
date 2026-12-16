#!/usr/bin/env bash
# Hermetic tests for scripts/onboard.sh and the generalised install-drs-agent.sh / configure-drs.sh /
# drs-test.sh. A stateful fake `aws` (tests/fake_aws.py) and a fake `terraform` sit first on PATH;
# no AWS credentials or network are used. Every aws invocation is logged and asserted on.
# Arguments, the onboarding run, reruns, the lab path and drills. The other parts are in the other test_onboard*.sh files; fixtures are in onboard_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/onboard_common.sh"

# (a) --help
reset "$FRESH"; run onboard.sh --help
[[ $RC -eq 0 ]] && grep -q 'Usage:' "$T/out" && [[ ! -s "$LOG" ]] && ok "--help exits 0 with usage" || bad "--help (rc=$RC)"

# (b) argument validation: exit 2 before any AWS call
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

finish
