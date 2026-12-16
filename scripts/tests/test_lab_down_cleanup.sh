#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
# Security groups, snapshots, volumes, extra hosts and several file systems. The other parts are in the other test_lab_down*.sh files; fixtures are in lab_common.sh.
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"

# --- issue 36: SG polling, destroy retry, snapshot cleanup ---
SNAPS2='[["snap-0aaaaaaaaaaaaaaaa",100,"completed"],["snap-0bbbbbbbbbbbbbbbb",100,"completed"],["snap-0cccccccccccccccc",50,"completed"]]'
sgcount() { grep -c "^ec2 delete-security-group --group-id $1" "$LOG"; }

# SG blocked twice, then deleted after polling
reset "$(jq -c '.sg_block=2' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^retry later' "$T/out" && ! grep -q '^FAILED' "$T/out" && [[ $(sgcount sg-0222222222222222) -eq 3 ]] \
  && grep -q 'deleted security group sg-0222222222222222' "$T/out" && ok "SG dependency, then deleted after polling" || bad "sg poll success (rc=$RC)"

# SG still blocked after polls: retry later, no extra calls beyond polls
reset "$(jq -c '.sg_block=100' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_POLLS=2" run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^retry later:' "$T/out" && [[ $(sgcount sg-0222222222222222) -ge 3 ]] \
  && ok "SG blocked after polls: retry later, rc 0" || bad "sg poll exhausted (rc=$RC)"

# destroy fails once; step e is re-run and destroy retried once
reset "$(jq -c '.sg_block=2' <<<"$FULL")"; : >"$T/failonce"; EXTRA_ENV="LAB_DOWN_POLLS=1 FAKE_TF_FAIL_ONCE=$T/failonce" run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^FAILED' "$T/out" && [[ $(grep -c '^terraform .*destroy' "$LOG") -eq 2 ]] && [[ $(sgcount sg-0222222222222222) -eq 3 ]] \
  && ok "destroy fails once: e re-run, destroy retried, rc 0" || bad "destroy retry (rc=$RC)"
# snapshots: collected before the source server is deleted, exactly those deleted, after destroy
reset "$(jq -c --argjson s "$SNAPS2" '.recovery_snapshots=["snap-0aaaaaaaaaaaaaaaa","snap-0bbbbbbbbbbbbbbbb"] | .snapshots=$s' <<<"$FULL")"; run lab-down.sh --yes
rs=$(line_of '^drs describe-recovery-snapshots --source-server-id s-0123456789abcdef0'); x=$(line_of '^drs delete-source-server'); f=$(line_of '^terraform .*destroy'); ds=$(line_of '^ec2 delete-snapshot')
[[ $RC -eq 0 && -n "$rs$x$f$ds" ]] && (( rs < x && f < ds )) && [[ $(grep -c '^ec2 delete-snapshot' "$LOG") -eq 2 ]] \
  && grep -q 'delete-snapshot --snapshot-id snap-0aaaaaaaaaaaaaaaa' "$LOG" && grep -q 'delete-snapshot --snapshot-id snap-0bbbbbbbbbbbbbbbb' "$LOG" \
  && ! grep -q 'delete-snapshot --snapshot-id snap-0cccccccccccccccc' "$LOG" && grep -q 'snap-0cccccccccccccccc' "$T/out" && grep -q 'purge-orphan-snapshots' "$T/out" \
  && ok "snapshots collected before b; exactly those deleted after f; others only listed" || bad "snapshot cleanup (rc=$RC rs=$rs x=$x f=$f ds=$ds)"

# not-found snapshot tolerated (DRS rotated it)
reset "$(jq -c '.recovery_snapshots=["snap-0dddddddddddddddd","snap-0aaaaaaaaaaaaaaaa"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^FAILED' "$T/out" && grep -q '^skipped: h) delete-snapshot snap-0dddddddddddddddd' "$T/out" && grep -q '^ok: h) delete-snapshot snap-0aaaaaaaaaaaaaaaa' "$T/out" \
  && ok "snapshot NotFound tolerated" || bad "snapshot notfound (rc=$RC)"

# real delete error: FAILED, rc 1
reset "$(jq -c '.recovery_snapshots=["snap-0aaaaaaaaaaaaaaaa"] | .errors={"ec2 delete-snapshot":"UnauthorizedOperation) not allowed"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: h) delete-snapshot' "$T/out" && ok "snapshot delete error: FAILED rc 1" || bad "snapshot error (rc=$RC)"

# collection error (not NotFound): FAILED rc 1, nothing deleted
reset "$(jq -c '.recovery_snapshots=["snap-0aaaaaaaaaaaaaaaa"] | .errors={"drs describe-recovery-snapshots":"AccessDeniedException) not authorized"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: h) describe-recovery-snapshots' "$T/out" && ! grep -q '^ec2 delete-snapshot' "$LOG" \
  && ok "snapshot collection error: FAILED rc 1" || bad "collect error (rc=$RC)"

# malformed snapshot id is never used
reset "$(jq -c '.recovery_snapshots=["snap-0aaaaaaaaaaaaaaaa;rm","not-a-snap"]' <<<"$FULL")"; run lab-down.sh --yes
! grep -q '^ec2 delete-snapshot' "$LOG" && ok "invalid snapshot ids ignored" || bad "snapshot id regex"

# no flag: orphans are never deleted
reset "$(jq -c --argjson s "$SNAPS2" '.snapshots=$s | .agent=false | .recovery_instances=[]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-snapshot' "$LOG" && ok "no flag: orphan snapshots untouched" || bad "no flag orphans (rc=$RC)"

# M-8: an explicit --region that differs from the Terraform region aborts before any change
reset "$FULL"; run lab-down.sh --yes --region eu-west-1
[[ $RC -eq 2 ]] && grep -q 'eu-west-1' "$T/out" && grep -q 'us-east-1' "$T/out" && ! grep -qE '^(aws|drs|ec2|ssm|lambda|sts)|terraform .*destroy|terraform .*apply' "$LOG" \
  && ok "region mismatch: rc 2, no aws call, no destroy" || bad "region mismatch (rc=$RC)"
reset "$FULL"; EXTRA_ENV="REGION=eu-west-1" run lab-down.sh --yes
[[ $RC -eq 2 ]] && ! grep -q 'terraform .*destroy' "$LOG" && ok "REGION env mismatch aborts too" || bad "REGION env mismatch (rc=$RC)"
reset "$FULL"; run lab-down.sh --yes --region us-east-1
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && ok "matching --region is accepted" || bad "matching region (rc=$RC)"

# M-7: the purge counts source servers with --filters '{}'
# --purge-orphan-snapshots: zero servers and zero recovery instances -> deletes all tagged
reset "$(jq -c --argjson s "$SNAPS2" '.snapshots=$s | .agent=false | .recovery_instances=[]' <<<"$FULL")"; run lab-down.sh --yes --purge-orphan-snapshots
[[ $RC -eq 0 ]] && grep -q "^drs describe-source-servers --filters {} --query length(items)" "$LOG" && [[ $(grep -c '^ec2 delete-snapshot' "$LOG") -eq 3 ]] && ok "purge with an empty region deletes the orphans (count passes --filters)" || bad "purge empty (rc=$RC)"
# refused while another source server exists
reset "$(jq -c --argjson s "$SNAPS2" '.snapshots=$s | .agent=false | .recovery_instances=[] | .other_servers=1' <<<"$FULL")"; run lab-down.sh --yes --purge-orphan-snapshots
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-snapshot' "$LOG" && grep -q 'purge refused' "$T/out" && ok "purge refused: other source server" || bad "purge refuse servers (rc=$RC)"
# refused while a recovery instance exists (lab one is terminated; add a foreign one that stays)
reset "$(jq -c --argjson s "$SNAPS2" '.snapshots=$s | .agent=false | .recovery_instances=["i-0fffffffffffffff"] | .errors={"drs terminate-recovery-instances":"ResourceNotFoundException) not found"}' <<<"$FULL")"; run lab-down.sh --yes --purge-orphan-snapshots
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-snapshot' "$LOG" && grep -q 'purge refused' "$T/out" && ok "purge refused: recovery instance" || bad "purge refuse instances (rc=$RC)"
# purge needs a region
reset "$FULL" down; run lab-down.sh --yes --purge-orphan-snapshots
[[ $RC -eq 1 ]] && grep -q '^FAILED: h) --purge-orphan-snapshots needs a region' "$T/out" && ok "purge without region: FAILED" || bad "purge no region (rc=$RC)"

# no region: skipped message carries the hint
reset "$FULL" down; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'pass --region <region> (or set AWS_REGION)' "$T/out" && ok "no region: hint printed" || bad "region hint (rc=$RC)"

# dry-run lists the new step and flag
reset "$FULL"; run lab-down.sh --dry-run --purge-orphan-snapshots
grep -q '^h) delete the EBS snapshots' "$T/out" && grep -q 'purge-orphan-snapshots: delete' "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run lists step h and purge" || bad "dry-run h"
run lab-down.sh --help
grep -q -- '--purge-orphan-snapshots' "$T/out" && ok "usage lists the flag" || bad "usage"

# --- #51: --purge-orphan-volumes ---
VOLS3='[["vol-0aaaaaaaaaaaaaaaa",100,"available"],["vol-0bbbbbbbbbbbbbbbb",35,"in-use"],["vol-0cccccccccccccccc",35,"available"]]'
idle() { jq -c --argjson v "$VOLS3" '.volumes=$v | .agent=false | .recovery_instances=[]' <<<"$FULL"; }
# no flag: volumes never deleted
reset "$(idle)"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-volume' "$LOG" && grep -q 'purge-orphan-volumes' "$T/out" && ok "no flag: volumes untouched, hint printed" || bad "no flag volumes (rc=$RC)"
# flag + idle region: only available volumes deleted, in-use kept, after destroy and before the listing
reset "$(idle)"; run lab-down.sh --yes --purge-orphan-volumes
f=$(line_of '^terraform .*destroy'); dv=$(line_of '^ec2 delete-volume'); l=$(line_of '^ec2 describe-volumes --filters Name=tag-key,Values=AWSElasticDisasterRecoveryManaged --query Volumes\[\].\[')
[[ $RC -eq 0 && $(grep -c '^ec2 delete-volume' "$LOG") -eq 2 ]] && grep -q 'delete-volume --volume-id vol-0aaaaaaaaaaaaaaaa' "$LOG" && grep -q 'delete-volume --volume-id vol-0cccccccccccccccc' "$LOG" \
  && ! grep -q 'delete-volume --volume-id vol-0bbbbbbbbbbbbbbbb' "$LOG" && grep -q 'Name=status,Values=available' "$LOG" && (( f < dv )) \
  && ok "volume purge: only unattached DRS-tagged volumes, after destroy" || bad "volume purge (rc=$RC f=$f dv=$dv l=$l)"
# refused while a source server exists
reset "$(jq -c '.other_servers=1' <<<"$(idle)")"; run lab-down.sh --yes --purge-orphan-volumes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-volume' "$LOG" && grep -q 'volume purge refused' "$T/out" && ok "volume purge refused: other source server" || bad "vol refuse servers (rc=$RC)"
# refused while a recovery instance exists
reset "$(jq -c '.recovery_instances=["i-0fffffffffffffff"] | .errors={"drs terminate-recovery-instances":"ResourceNotFoundException) not found"}' <<<"$(idle)")"; run lab-down.sh --yes --purge-orphan-volumes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 delete-volume' "$LOG" && grep -q 'volume purge refused' "$T/out" && ok "volume purge refused: recovery instance" || bad "vol refuse instances (rc=$RC)"
# needs a region
reset "$FULL" down; run lab-down.sh --yes --purge-orphan-volumes
[[ $RC -eq 1 ]] && grep -q '^FAILED: i) --purge-orphan-volumes needs a region' "$T/out" && ok "volume purge without region: FAILED" || bad "vol no region (rc=$RC)"
# delete error is FAILED; NotFound is tolerated
reset "$(jq -c '.errors={"ec2 delete-volume":"UnauthorizedOperation) not allowed"}' <<<"$(idle)")"; run lab-down.sh --yes --purge-orphan-volumes
[[ $RC -eq 1 ]] && grep -q '^FAILED: i) purge delete-volume' "$T/out" && ok "volume delete error: FAILED rc 1" || bad "vol delete error (rc=$RC)"
# dry-run and usage mention it
reset "$FULL"; run lab-down.sh --dry-run --purge-orphan-volumes
grep -q '^i) --purge-orphan-volumes' "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run lists step i" || bad "dry-run i"
run lab-down.sh --help
grep -q -- '--purge-orphan-volumes' "$T/out" && ok "usage lists the volume flag" || bad "usage vol"

# --- #78: --extra-host ---
reset "$(EXTRA_STATE)"; run lab-down.sh --yes --extra-host "$X:cg_app02"
[[ $RC -eq 0 ]] && grep -q "disconnect-source-server --source-server-id $XS" "$LOG" && grep -q "delete-source-server --source-server-id $XS" "$LOG" \
  && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" \
  && grep -q 'lab_cleanup.*cg_app01' "$LOG" && grep -q 'lab_cleanup.*cg_app02' "$LOG" \
  && ok "extra host: source server deleted and its consistency group cleaned" || bad "extra host (rc=$RC)"
f=$(line_of '^terraform .*destroy'); xd=$(line_of "delete-source-server --source-server-id $XS"); c2=$(line_of 'lab_cleanup.*cg_app02'); ds=$(line_of 'delete-snapshot --snapshot-id snap-0bbbbbbbbbbbbbbbb')
(( xd < c2 && c2 < f && f < ds )) && ok "extra host: deleted before cleanup and destroy; its snapshot deleted after destroy" || bad "extra order xd=$xd c2=$c2 f=$f ds=$ds"
: >"${AID}$XS"; reset "$(EXTRA_STATE)"; run lab-down.sh --yes --extra-host "$X:cg_app02"
[[ $RC -eq 0 && ! -e "${AID}$XS" ]] && ok "#226: extra host: its launch action id file is removed" || bad "#226 extra (rc=$RC)"
: >"${AID}$XS"; reset "$(EXTRA_STATE)"; run lab-down.sh --yes
[[ -e "${AID}$XS" ]] && ok "#226: extra server not named: its action id file is kept" || bad "#226 extra kept"
# only named instances are touched: without the flag the extra server is left alone
reset "$(EXTRA_STATE)"; run lab-down.sh --yes
! grep -q "$XS" "$LOG" && ok "no flag: other hosts' servers untouched" || bad "extra touched without flag"
# validation
reset "$FULL"; run lab-down.sh --yes --extra-host 'not-an-instance'
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "invalid --extra-host: rc 2, no calls" || bad "extra invalid (rc=$RC)"
reset "$FULL"; run lab-down.sh --yes --extra-host "$X:bad;cg"
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "invalid consistency group: rc 2" || bad "extra cg invalid (rc=$RC)"
# lab with two sources (Terraform output "sources"): the second is torn down like an --extra-host, no flag needed
reset "$(EXTRA_STATE)"; EXTRA_ENV="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"$X\"}" run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q "delete-source-server --source-server-id $XS" "$LOG" && grep -q 'lab_cleanup.*cg_app02' "$LOG" \
  && grep -q 'lab_cleanup.*cg_app01' "$LOG" && ok "lab sources output: second source and its consistency group torn down" || bad "lab sources (rc=$RC)"
# #125: a lab with two file systems on one orchestrator (Terraform outputs host_backends and backends): every
# per-file-system step runs once per registry name on the one Lambda (looked up once per lock check and once for
# c: 3 times, as with one file system), and the SSM parameters of both prefixes go
reset "$(EXTRA_STATE)"; EXTRA_ENV="$TWO_FS" run lab-down.sh --yes
if [[ $RC -eq 0 ]] && grep -q 'lambda invoke .*"action":"lab_cleanup","consistencyGroup":"cg_app02","backend":"secondary"' "$LOG" \
   && grep -q 'lambda invoke .*"action":"lab_cleanup","consistencyGroup":"cg_app01","backend":"default"' "$LOG" \
   && grep -q 'lambda invoke .*{"action":"lab_release_ladder","backend":"secondary"}' "$LOG" \
   && grep -q 'lambda invoke .*{"action":"lab_release_ladder","backend":"default"}' "$LOG" \
   && grep -q 'lambda invoke .*"action":"ontap_get".*"backend":"secondary"' "$LOG" \
   && ! grep -q 'lambda invoke --function-name drs-fsxn2' "$LOG" \
   && [[ $(grep -c '^lambda get-function --function-name drs-fsxn-orchestrator' "$LOG") -eq 3 ]] \
   && [[ $(grep -c '^events disable-rule --name drs-fsxn-ladder-check' "$LOG") -eq 1 ]] \
   && grep -q 'get-parameters-by-path --path /drs-fsxn-secondary/host' "$LOG" && grep -q 'get-parameters-by-path --path /drs-fsxn/host' "$LOG"
then ok "two file systems, one Lambda: lock check, ladder release and cleanup per registry name; both prefixes cleaned"
else bad "two file systems (rc=$RC, get-function x$(grep -c '^lambda get-function' "$LOG"))"; fi
# #238: a second SVM on the primary file system (two registry names, one file system id): every per-name step runs for
# both names, and both prefixes are cleaned
HBS='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa"},"APP05":{"backend":"test","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn-test","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa"}}'
BKS='{"default":{"param_prefix":"/drs-fsxn","file_system_id":"fs-0aaaaaaaaaaaaaaaa","svm_name":"svm_drs"},"test":{"param_prefix":"/drs-fsxn-test","file_system_id":"fs-0aaaaaaaaaaaaaaaa","svm_name":"svm_test"}}'
reset "$(EXTRA_STATE)"; EXTRA_ENV="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP05\":\"$X\"} FAKE_TF_HOST_BACKENDS=$HBS FAKE_TF_BACKENDS=$BKS" run lab-down.sh --yes
if [[ $RC -eq 0 ]] && grep -q 'lambda invoke .*{"action":"lab_release_ladder","backend":"test"}' "$LOG" \
   && grep -q 'lambda invoke .*{"action":"lab_release_ladder","backend":"default"}' "$LOG" \
   && grep -q 'lambda invoke .*"action":"lab_cleanup","consistencyGroup":"cg_app05","backend":"test"' "$LOG" \
   && grep -q 'get-parameters-by-path --path /drs-fsxn-test/host' "$LOG" && grep -q 'get-parameters-by-path --path /drs-fsxn/host' "$LOG"
then ok "two SVMs on one file system: ladder release and cleanup per registry name; both prefixes cleaned"
else bad "two SVMs (rc=$RC)"; fi
# deferred minor (#125 phase 3): a lab with one file system and the backends output (the phase 3 lab): one target,
# named "default"; nothing goes without the name and nothing twice
HB1='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa"}}'
BK1='{"default":{"param_prefix":"/drs-fsxn","file_system_id":"fs-0aaaaaaaaaaaaaaaa","svm_name":"svm1"}}'
reset "$FULL"; EXTRA_ENV="FAKE_TF_HOST_BACKENDS=$HB1 FAKE_TF_BACKENDS=$BK1" run lab-down.sh --yes
if [[ $RC -eq 0 ]] && [[ $(grep -c 'lambda invoke .*{"action":"lab_release_ladder","backend":"default"}' "$LOG") -eq 1 ]] \
   && ! grep -q 'lambda invoke .*{"action":"lab_release_ladder"}' "$LOG" \
   && grep -q 'lambda invoke .*"action":"lab_cleanup","consistencyGroup":"cg_app01","backend":"default"' "$LOG" \
   && ! grep -E '^lambda invoke' "$LOG" | grep -v '"backend":"default"' | grep -q . \
   && [[ $(grep -c '^lambda get-function' "$LOG") -eq 3 ]]
then ok "one file system with the backends output: one target, every request names default"
else bad "one-entry backends (rc=$RC, get-function x$(grep -c '^lambda get-function' "$LOG"))"; fi
# deferred minor (#125 phase 3): with --ignore-lock-check a Lambda whose lookup failed is looked up once per lock
# check, not once per file system: two file systems cost the same lookups as one
DENY='.errors={"lambda get-function":"AccessDeniedException) not authorized to perform lambda:GetFunction"}'
reset "$(jq -c "$DENY" <<<"$(EXTRA_STATE)")"; EXTRA_ENV="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"$X\"}" run lab-down.sh --yes --ignore-lock-check
n1=$(grep -c '^lambda get-function' "$LOG")
reset "$(jq -c "$DENY" <<<"$(EXTRA_STATE)")"; EXTRA_ENV="$TWO_FS" run lab-down.sh --yes --ignore-lock-check
n2=$(grep -c '^lambda get-function' "$LOG")
[[ $n1 -gt 0 && $n2 -eq $n1 ]] && grep -q "lock check not verified on:.*(default).*(secondary)" "$T/out" \
  && ok "failed Lambda lookup with --ignore-lock-check: once per check, not per file system ($n2)" \
  || bad "repeated get-function (one fs x$n1, two fs x$n2)"
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '"backend"' "$LOG" && ok "no registry names (single form): no backend in any request" || bad "single form backend (rc=$RC)"
reset "$FULL"; EXTRA_ENV="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"$X\"}" run lab-down.sh --dry-run
grep -q 'other lab sources: *(terraform output sources)' "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run names the lab's other sources without calling terraform" || bad "dry-run lab sources"
reset "$FULL"; run lab-down.sh --dry-run --extra-host "$X:cg_app02"
grep -q "extra hosts: *$X" "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run lists the extra host" || bad "dry-run extra"
finish
