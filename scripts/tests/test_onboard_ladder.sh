#!/usr/bin/env bash
# Hermetic tests for scripts/onboard.sh and the generalised install-drs-agent.sh / configure-drs.sh /
# drs-test.sh. A stateful fake `aws` (tests/fake_aws.py) and a fake `terraform` sit first on PATH;
# no AWS credentials or network are used. Every aws invocation is logged and asserted on.
# Progress records, boot login, the snapshot ladder and several file systems. The other parts are in the other test_onboard*.sh files; fixtures are in onboard_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/onboard_common.sh"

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

finish
