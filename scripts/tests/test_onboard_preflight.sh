#!/usr/bin/env bash
# Hermetic tests for scripts/onboard.sh and the generalised install-drs-agent.sh / configure-drs.sh /
# drs-test.sh. A stateful fake `aws` (tests/fake_aws.py) and a fake `terraform` sit first on PATH;
# no AWS credentials or network are used. Every aws invocation is logged and asserted on.
# Host settings, fencing tag, preflight and replication settings. The other parts are in the other test_onboard*.sh files; fixtures are in onboard_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/onboard_common.sh"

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

finish
