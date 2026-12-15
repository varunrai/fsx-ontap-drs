#!/usr/bin/env bash
# Hermetic tests for scripts/lab-down.sh (fake aws + fake terraform on PATH; no credentials, no network).
set -u
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
. "$ROOT/scripts/tests/lab_common.sh"
DELETES='delete-volume|delete-snapshot|--force'  # the default run never deletes these

reset "$FULL"; run lab-down.sh --help
[[ $RC -eq 0 && ! -s "$LOG" ]] && grep -q Usage "$T/out" && ok "--help rc 0" || bad "--help (rc=$RC)"
reset "$FULL"; run lab-down.sh --bogus
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "unknown flag rc 2" || bad "unknown flag (rc=$RC)"

reset "$FULL"; run lab-down.sh --dry-run; r1=$RC; cp "$T/out" "$T/out1"
run lab-down.sh --dry-run
[[ $r1 -eq 0 && $RC -eq 0 && ! -s "$LOG" ]] && cmp -s "$T/out" "$T/out1" && grep -q 'g) list' "$T/out" \
  && ok "--dry-run twice: rc 0, identical output, no aws/terraform calls" || bad "--dry-run (rc=$r1/$RC, calls=$(wc -l <"$LOG"))"
EXTRA_ENV="REGION=eu-west-1 DRS_FSXN_PREFIX=/p" run lab-down.sh --dry-run
grep -q 'eu-west-1' "$T/out" && grep -q '/p' "$T/out" && [[ ! -s "$LOG" ]] && ok "--dry-run shows resolved region/prefix" || bad "dry-run names"

reset "$FULL"; run lab-down.sh
[[ $RC -eq 2 && ! -s "$LOG" ]] && ok "no --yes: rc 2, no calls at all" || bad "no --yes (rc=$RC)"

reset "$FULL"; run lab-down.sh --yes
t=$(line_of '^drs terminate-recovery-instances'); d=$(line_of '^drs disconnect-source-server'); x=$(line_of '^drs delete-source-server')
c=$(line_of '^lambda invoke.*lab_cleanup'); s=$(line_of '^ssm delete-parameters'); g=$(line_of '^ec2 delete-security-group'); f=$(line_of '^terraform .*destroy'); l=$(line_of '^ec2 describe-volumes')
if [[ $RC -eq 0 && -n "$t$d$x$c$s$g$f$l" ]] && (( t < d && d < x && x < c && c < s && s < g && g < f && f < l )); then
  ok "full teardown order a($t) b($d,$x) c($c) d($s) e($g) f($f) g($l)"
else bad "full order (rc=$RC t=$t d=$d x=$x c=$c s=$s g=$g f=$f l=$l)"; fi
# #328: a failed lab_cleanup is FAILED by its exit status, with the Lambda's message
reset "$(jq -c '.lab_cleanup_error = "consistency group busy"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -ne 0 ]] && grep -q '^FAILED: c) lab_cleanup.*consistency group busy' "$T/out" \
  && ok "failed lab_cleanup: FAILED with the Lambda's message" || bad "failed lab_cleanup (rc=$RC)"
reset "$FULL"; run lab-down.sh --yes
grep -q 'lab_cleanup.*cg_app01' "$LOG" && grep -q 'terminate-recovery-instances --recovery-instance-ids i-0eeeeeeeeeeeeeee' "$LOG" \
  && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" && ok "lab_cleanup payload and scoped ids" || bad "scoping"
[[ $(grep -c '^ec2 delete-security-group' "$LOG") -eq 2 ]] && grep -q 'sg-0222222222222222' "$LOG" && grep -q 'sg-0333333333333333' "$LOG" \
  && ! grep -q 'sg-0111111111111111' "$LOG" && ok "only the DRS Replication/Conversion SGs deleted" || bad "SG scoping"
grep -q 'delete-parameters --names /drs-fsxn/host/APP01' "$LOG" && grep -q 'delete-parameters --names /drs-fsxn/disks/APP01' "$LOG" \
  && grep -q 'delete-parameters --names /drs-fsxn/onboarding/APP01' "$LOG" \
  && ok "SSM deletes only under <prefix>/host, /disks and /onboarding" || bad "ssm scoping"
! grep -qE "$DELETES" "$LOG" && grep -q 'vol-0aaaaaaaaaaaaaaaa' "$T/out" && grep -q 'snap-0aaaaaaaaaaaaaaaa' "$T/out" && grep -q manually "$T/out" \
  && ok "leftover volumes/snapshots listed, never deleted" || bad "leftovers"
grep -q '^ok: ' "$T/out" && ok "ok: lines present" || bad "ok lines"

# second run after full teardown (terraform state now empty)
: >"$LOG"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'already gone' "$T/out" && grep -q '^skipped:' "$T/out" && ! grep -qE '^drs (terminate|disconnect|delete)|^terraform .*destroy|^lambda invoke|delete-parameters' "$LOG" \
  && ok "second run: rc 0, already gone, no mutating calls" || bad "second run (rc=$RC)"

# CONFIRM=yes works
reset "$FULL"; EXTRA_ENV="CONFIRM=yes" run lab-down.sh
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && ok "CONFIRM=yes accepted" || bad "CONFIRM=yes (rc=$RC)"

# partial lab-up: infra exists, no Lambda, no DRS server, no params/SGs
reset "$(jq -c '.agent=false | .no_lambda=true | .recovery_instances=[] | .params={} | .sgs=[]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^skipped: c)' "$T/out" && grep -q '^skipped: a)' "$T/out" && grep -q '^skipped: b)' "$T/out" \
  && ! grep -q '^lambda invoke' "$LOG" && grep -q '^terraform .*destroy' "$LOG" && ! grep -qE "$DELETES" "$LOG" \
  && grep -q '^skipped: 0) lock check' "$T/out" \
  && ok "partial lab: rc 0 with skipped lines (lock check too), destroy still runs" || bad "partial lab (rc=$RC)"

# already-disconnected server is only deleted
reset "$(jq -c '.server_disconnected=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^drs disconnect-source-server' "$LOG" && grep -q '^drs delete-source-server' "$LOG" \
  && ok "disconnected server: delete only" || bad "disconnected (rc=$RC)"

# --- fix round 1: errors are not "not found" ---
# (a) invalid credentials: rc 1, nothing mutated
reset "$(jq -c '.errors={"sts get-caller-identity":"ExpiredToken) when calling the GetCallerIdentity operation: token expired"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -qi 'credentials' "$T/out" && ! grep -qE '^(drs (terminate|disconnect|delete)|lambda invoke|ssm delete|ec2 delete|terraform .*destroy)' "$LOG" \
  && ! grep -q 'already gone' "$T/out" && ok "invalid credentials: rc 1, no mutating call" || bad "credentials (rc=$RC)"

# (b) AccessDenied on delete-source-server: FAILED, later steps still attempted, rc 1
reset "$(jq -c '.errors={"drs delete-source-server":"AccessDeniedException) when calling DeleteSourceServer: not authorized"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: b)' "$T/out" && grep -q 'AccessDenied' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && grep -q '^lambda invoke' "$LOG" && grep -q '^ssm delete-parameters' "$LOG" && grep -q '^ec2 delete-security-group' "$LOG" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "AccessDenied on step b: FAILED, c..f still attempted, rc 1" || bad "accessdenied (rc=$RC)"
# ... and the rerun must not claim "already gone" while a failure stands
reset "$(jq -c '.errors={"drs describe-source-servers":"AccessDeniedException) when calling DescribeSourceServers"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED:' "$T/out" && ! grep -q 'already gone' "$T/out" && ok "lookup AccessDenied: rc 1" || bad "lookup denied (rc=$RC)"

# (c) genuine NotFound on each tolerant step: rc 0, skipped
nf() { # name key message
  reset "$(jq -c --arg k "$2" --arg m "$3" '.errors={($k):$m}' <<<"$FULL")"; run lab-down.sh --yes
  [[ $RC -eq 0 ]] && grep -q '^skipped:' "$T/out" && ! grep -q '^FAILED' "$T/out" && ok "NotFound on $1: rc 0" || bad "NotFound $1 (rc=$RC)"
}
nf "terminate" "drs terminate-recovery-instances" "ResourceNotFoundException) recovery instance does not exist"
nf "disconnect" "drs disconnect-source-server" "ResourceNotFoundException) source server not found"
nf "delete-source-server" "drs delete-source-server" "ResourceNotFoundException) source server not found"
nf "get-function" "lambda get-function" "ResourceNotFoundException) Function not found"
nf "delete-parameters" "ssm delete-parameters" "ParameterNotFound) parameter not found"
nf "delete-security-group" "ec2 delete-security-group" "InvalidGroup.NotFound) group does not exist"

# #226: the saved post-launch action id (configure-drs.sh) of each deleted source server is removed, no other file
AID="$T/actions/.launch-action-id-"
actions() { rm -f "$T/actions"/.launch-action-id-*; : >"${AID}s-0123456789abcdef0"; : >"${AID}s-0cccccccccccccccc"; }
actions; reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 && ! -e "${AID}s-0123456789abcdef0" && -e "${AID}s-0cccccccccccccccc" ]] \
  && grep -q '^ok: b) removed the saved launch action id .*s-0123456789abcdef0' "$T/out" \
  && ok "#226: the deleted server's launch action id file is removed, another server's is kept" || bad "#226 action id (rc=$RC)"
actions; reset "$(jq -c '.errors={"drs delete-source-server":"ResourceNotFoundException) source server not found"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 0 && ! -e "${AID}s-0123456789abcdef0" ]] && ok "#226: server already gone: its action id file is removed" \
  || bad "#226 not found (rc=$RC)"
actions; reset "$(jq -c '.errors={"drs delete-source-server":"AccessDeniedException) not authorized"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 1 && -e "${AID}s-0123456789abcdef0" ]] && ok "#226: delete-source-server failed: the action id file is kept" \
  || bad "#226 delete failed (rc=$RC)"
rm -f "$T/actions"/.launch-action-id-*; reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q 'launch action id' "$T/out" && ok "#226: no saved file: nothing reported" || bad "#226 no file"

# (d) terraform state list fails for another reason: rc 1, never "already destroyed"
reset "$FULL"; EXTRA_ENV="FAKE_TF_STATE_ERR=Error:_backend_initialization_required" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: terraform state list' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" && ok "state list failure: rc 1" || bad "state list (rc=$RC)"
grep -q '^terraform .*init' "$LOG" && ok "init runs when .terraform is missing" || bad "init"

# (e) DependencyViolation on SG delete: retry later, rc 0
reset "$(jq -c '.errors={"ec2 delete-security-group":"DependencyViolation) resource sg has a dependent object"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^retry later:' "$T/out" && ! grep -q '^FAILED' "$T/out" && ! grep -q 'already gone' "$T/out" \
  && ok "DependencyViolation: retry later, rc 0" || bad "dependency (rc=$RC)"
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
X='i-0bbbbbbbbbbbbbbbb'; XS='s-0bbbbbbbbbbbbbbbb'
EXTRA_STATE() { jq -c --arg x "$X" --arg s "$XS" '.extra_servers=[[$s,$x]] | .extra_recovery_snapshots=["snap-0bbbbbbbbbbbbbbbb"] | .snapshots += [["snap-0bbbbbbbbbbbbbbbb",100,"completed"]]' <<<"$FULL"; }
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
HB3='{"APP01":{"backend":"default","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn","fsx_file_system_id":"fs-0aaaaaaaaaaaaaaaa"},"APP02":{"backend":"secondary","function":"drs-fsxn-orchestrator","param_prefix":"/drs-fsxn-secondary","fsx_file_system_id":"fs-0bbbbbbbbbbbbbbbb"}}'
BK='{"default":{"param_prefix":"/drs-fsxn","file_system_id":"fs-0aaaaaaaaaaaaaaaa","svm_name":"svm1"},"secondary":{"param_prefix":"/drs-fsxn-secondary","file_system_id":"fs-0bbbbbbbbbbbbbbbb","svm_name":"svm2"}}'
TWO_FS="FAKE_TF_SOURCES={\"APP01\":\"i-0123456789abcdef0\",\"APP02\":\"$X\"} FAKE_TF_HOST_BACKENDS=$HB3 FAKE_TF_BACKENDS=$BK FAKE_TF_FSX_IDS={\"primary\":\"fs-0aaaaaaaaaaaaaaaa\",\"secondary\":\"fs-0bbbbbbbbbbbbbbbb\"}"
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
# --- #180 step 0: snapshot locks must never leave the lab half deleted
SOON="$(date -u -d '+1 hour' +%Y-%m-%dT%H:%M:%S+00:00)"; PAST=2000-01-01T00:00:00Z
MUT='^drs terminate|^drs disconnect|^drs delete|^ssm delete|^ec2 delete|destroy|lab_cleanup'
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'locked until' "$T/out" && grep -q -- '--wait-locks' "$T/out" \
  && ok "lock in the future: rc 3, nothing deleted, says when" || bad "locked refuse (rc=$RC)"
reset "$(jq -c --arg l "$PAST" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
z=$(line_of '^lambda invoke.*ontap_get'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$z" && -n "$t" ]] && (( z < t )) && grep -q '^ok: 0) lock check' "$T/out" \
  && ok "expired locks: step 0 before a, teardown runs" || bad "expired locks (rc=$RC z=$z t=$t)"
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && grep -q 'waiting' "$T/out" \
  && ok "--wait-locks waits for the lock, then tears down" || bad "--wait-locks (rc=$RC)"
# #319: with --ignore-lock-check a ladder that could not be detached keeps locking: --wait-locks must not wait for ever
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l] | .release_fails=true' <<<"$FULL")"; run lab-down.sh --yes --wait-locks --ignore-lock-check
[[ $RC -eq 3 ]] && grep -q 'could not be detached' "$T/out" && grep -q 'would never end' "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" && ok "--wait-locks with an undetached ladder: rc 3, no endless wait" \
  || bad "wait with an undetached ladder (rc=$RC)"
reset "$(jq -c '.snap_locks=["2099-01-01T00:00:00Z"]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'longer than' "$T/out" \
  && ok "lock beyond lock_max_hours: rc 3 even with --wait-locks" || bad "beyond cap (rc=$RC)"
# #268: a drill that passes during the wait extends its restore point's lock to now + lock_max_hours; that lock ends
# after lab-down's start + lock_max_hours but within lock_max_hours of the check that sees it, so it is waited out.
NOW=$(date -u +%s); L1="$(date -u -d "@$((NOW + 3500))" +%Y-%m-%dT%H:%M:%S+00:00)"
L2="$(date -u -d "@$((NOW + 3603))" +%Y-%m-%dT%H:%M:%S+00:00)"
reset "$(jq -c --arg a "$L1" --arg b "$L2" --arg p "$PAST" '.snap_locks=[$a,$a,$b,$p]' <<<"$FULL")"
EXTRA_ENV="FAKE_TF_LOCK_MAX_HOURS=1 LAB_DOWN_LOCK_SLEEP=5" run lab-down.sh --yes --wait-locks
[[ $RC -eq 0 ]] && ! grep -q 'longer than' "$T/out" && grep -q "waiting: a lab snapshot is locked until ${L2%+00:00}Z" "$T/out" \
  && grep -q '^terraform .*destroy' "$LOG" && ok "lock extended during the wait, within lock_max_hours of now: waited out (#268)" \
  || bad "extended lock during the wait (rc=$RC)"
NOW=$(date -u +%s); L3="$(date -u -d "@$((NOW + 3700))" +%Y-%m-%dT%H:%M:%S+00:00)"
reset "$(jq -c --arg a "$L3" '.snap_locks=[$a]' <<<"$FULL")"; EXTRA_ENV="FAKE_TF_LOCK_MAX_HOURS=1" run lab-down.sh --yes --wait-locks
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'longer than lock_max_hours (1 h)' "$T/out" \
  && ok "lock beyond now + lock_max_hours at the first check: rc 3, nothing changed" || bad "first-check cap (rc=$RC)"
reset "$(jq -c '.snap_locks=["garbage"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "unreadable lock: rc 3, nothing deleted" || bad "unreadable lock (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q -- '--ignore-lock-check' "$T/out" \
  && ok "lock check failed: rc 3, nothing deleted" || bad "check failed (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
[[ $RC -eq 0 ]] && grep -q '^terraform .*destroy' "$LOG" && ok "--ignore-lock-check proceeds" || bad "ignore (rc=$RC)"
# review #190: a failing `aws lambda invoke` (not a FunctionError) must not read as "no lock"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l] | .errors={"lambda invoke":"TooManyRequestsException"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'TooManyRequests' "$T/out" \
  && ok "lambda invoke error: rc 3, nothing deleted, error shown" || bad "invoke error (rc=$RC)"
reset "$(jq -c '.snap_locks=["2026-12-08T10:00:00"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "lock time without an offset: unreadable, rc 3" || bad "no offset (rc=$RC)"
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
! grep -q 'no running snapshot lock' "$T/out" && grep -q 'not verified' "$T/out" && ok "--ignore-lock-check does not claim no lock" || bad "ignore wording"
JUST="$(date -u -d '-60 seconds' +%Y-%m-%dT%H:%M:%SZ)"  # expired, but within the margin
reset "$(jq -c --arg l "$JUST" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_LOCK_MARGIN=300" run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && ok "lock within the safety margin still stops" || bad "margin (rc=$RC)"
# #183: the ladder keeps creating locked snapshots, so lab-down releases it (lab-only action) before it waits
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" && -n "$t" ]] && (( r < t )) && ok "--wait-locks releases the ladder before waiting and before step a" || bad "release with wait (rc=$RC r=$r t=$t)"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -q 'lab_release_ladder' "$LOG" && ok "lock without --wait-locks: ladder not released (nothing changed)" || bad "no release on stop (rc=$RC)"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p]' <<<"$FULL")"; run lab-down.sh --yes
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" ]] && (( r < t )) && ok "no running lock: ladder still released before teardown" || bad "release when free (rc=$RC)"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .release_fails=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -qE "$MUT" "$LOG" && grep -q 'lab_release_ladder' "$T/out" && ok "release failure stops (rc 3)" || bad "release failure (rc=$RC)"
# review #191 C1: a failed lock check skipped with --ignore-lock-check must still release the ladder, or the
# Lambda is destroyed while the ladder keeps locking new snapshots and nothing can detach it on the rerun
reset "$(jq -c '.ontap_fail=["/storage/volumes"]' <<<"$FULL")"; run lab-down.sh --yes --ignore-lock-check
r=$(line_of 'lambda invoke.*lab_release_ladder'); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$r" && -n "$t" ]] && (( r < t )) && ok "--ignore-lock-check after a failed check still releases the ladder" || bad "ignore release (rc=$RC r=$r)"
reset "$(jq -c '.no_lambda=true' <<<"$FULL")"; run lab-down.sh --yes
grep -q 'ladder may still be attached' "$T/out" && grep -q 'snapshot-policy none' "$T/out" \
  && ok "missing Lambda: says the ladder may still be attached and how to detach it" || bad "missing lambda note"
# #186: an air-gapped backup vault cannot be deleted before its minimum retention; destroy must still succeed
AG='module.backup[0].aws_backup_logically_air_gapped_vault.this[0]'
reset "$FULL"; EXTRA_ENV="FAKE_TF_STATE_EXTRA=$AG" run lab-down.sh --yes
r=$(line_of "state rm .*aws_backup_logically_air_gapped_vault"); d=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$r" && -n "$d" ]] && (( r < d )) && grep -q 'air-gapped' "$T/out" && grep -q 'minimum retention' "$T/out" \
  && ok "air-gapped vault left out of destroy, named with why" || bad "air-gapped vault (rc=$RC r=$r d=$d)"
reset "$FULL"; run lab-down.sh --yes
! grep -q 'state rm' "$LOG" && ok "no air-gapped vault: no state rm" || bad "state rm without vault"
reset "$FULL"; run lab-down.sh --dry-run
grep -q '^0) ' "$T/out" && [[ ! -s "$LOG" ]] && ok "dry-run lists step 0" || bad "dry-run step 0"

# #186: scratch volumes drsfsxn_rt_* left by backup-restore-test.sh block the SVM delete; delete them before destroy
RT="$(jq -c '.restored=[["fsvol-0ccccccccccccccc1","drsfsxn_rt_1700000000","vu-r"]]' <<<"$FULL")"
reset "$RT"; run lab-down.sh --yes
v=$(line_of '^fsx delete-volume --volume-id fsvol-0ccccccccccccccc1'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$v" && -n "$f" ]] && (( v < f )) && [[ $(grep -c '^fsx delete-volume' "$LOG") -eq 1 ]] \
  && grep -q 'SkipFinalBackup=true' "$LOG" && grep -q 'file-system-id.*fs-0aaaaaaaaaaaaaaaa' "$LOG" \
  && ok "scratch drsfsxn_rt_* volume deleted (only it) before terraform destroy" || bad "scratch volume (rc=$RC v=$v f=$f)"
reset "$FULL"; run lab-down.sh --yes
! grep -q '^fsx delete-volume' "$LOG" && grep -q '^fsx describe-volumes' "$LOG" \
  && ok "no scratch volume: describe only, nothing deleted" || bad "no scratch volume"
reset "$(jq -c '.fsx_describe_err="AccessDenied"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -ne 0 ]] && grep -q 'FAILED: .*scratch' "$T/out" && ! grep -q '^fsx delete-volume' "$LOG" \
  && ok "scratch volume lookup error: reported FAILED, nothing deleted" || bad "scratch lookup error (rc=$RC)"
reset "$FULL"; run lab-down.sh --dry-run
grep -q 'drsfsxn_rt_' "$T/out" && ok "dry-run lists the scratch volume step" || bad "dry-run scratch step"

# #187: ladder_check samples (<prefix>/ladder) and backup restore test records (<prefix>/backup) are lab leftovers too
reset "$(jq -c '.params.ladder=["/drs-fsxn/ladder/app01_data"] | .params.backup=["/drs-fsxn/backup/app01_data"]' <<<"$FULL")"
run lab-down.sh --yes
grep -q 'delete-parameters --names /drs-fsxn/ladder/app01_data' "$LOG" && grep -q 'delete-parameters --names /drs-fsxn/backup/app01_data' "$LOG" \
  && ok "SSM ladder samples and backup test records deleted" || bad "ladder/backup params"
# #285: more than one page (10) of parameters under one path: every one is deleted, in batches of 10
reset "$(jq -c '.params.disks=[range(23) | "/drs-fsxn/disks/i-0\(.)"]' <<<"$FULL")"; run lab-down.sh --yes
[[ $(jq '.params.disks | length' "$STATE") -eq 0 && $(grep -c '^ssm delete-parameters --names /drs-fsxn/disks/' "$LOG") -eq 3 ]] \
  && grep -q 'get-parameters-by-path --path /drs-fsxn/disks.*--output json' "$LOG" \
  && ok "23 parameters under one path: all deleted in 3 batches" || bad "paged params ($(jq -c '.params.disks' "$STATE"))"

# review #195 I4: the hourly ladder_check could freeze (extend) a lock while lab-down waits; its rule is disabled first
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$l,$p]' <<<"$FULL")"; run lab-down.sh --yes --wait-locks
d=$(line_of '^events disable-rule --name drs-fsxn-ladder-check'); r=$(line_of 'lambda invoke.*lab_release_ladder')
[[ $RC -eq 0 && -n "$d" && -n "$r" ]] && (( d < r )) && ok "ladder-check rule disabled before the ladder is released" || bad "disable rule (rc=$RC d=$d r=$r)"
reset "$(jq -c --arg l "$SOON" '.snap_locks=[$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && ! grep -q 'disable-rule' "$LOG" && ok "lock without --wait-locks: rule left enabled (nothing changed)" || bad "rule on stop"
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .no_rule=true' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'skipped: 0) ladder-check rule' "$T/out" && ok "no ladder-check rule (older deployment): noted, teardown goes on" || bad "no rule (rc=$RC)"

# #222: a stop after the release must not claim that nothing was changed
reset "$(jq -c --arg l "$SOON" --arg p "$PAST" '.snap_locks=[$p,$l]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 3 ]] && grep -q 'lab_release_ladder' "$LOG" && ! grep -q 'nothing was changed' "$T/out" \
  && grep -q 'ladder.*detached' "$T/out" && ! grep -qE "$MUT" "$LOG" \
  && ok "lock found after the release: the stop says the ladder was detached" || bad "stop after release (rc=$RC)"
# #222 (#202 review): the ladder is still released when the rule cannot be disabled; say what that causes
reset "$(jq -c --arg p "$PAST" '.snap_locks=[$p] | .errors={"events disable-rule":"AccessDeniedException"}' <<<"$FULL")"
run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'lab_release_ladder' "$LOG" && grep -q 'LADDER DRIFT' "$T/out" \
  && ok "rule not disabled: the drift alerts it causes are named" || bad "disable-rule failure note (rc=$RC)"

# #222 M6: c2 does not keep polling a scratch volume whose delete was refused
RT='[["fsvol-0bbbbbbbbbbbbbbb1","drsfsxn_rt_1","vu-rt"]]'
# (#145: a2 and the volume list before f describe too, so compare with one poll: polling would add describes)
reset "$(jq -c --argjson r "$RT" '.restored=$r | .errors={"fsx delete-volume":"BadRequest) locked"}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_POLLS=1" run lab-down.sh --yes; d1=$(grep -c '^fsx describe-volumes' "$LOG")
reset "$(jq -c --argjson r "$RT" '.restored=$r | .errors={"fsx delete-volume":"BadRequest) locked"}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q 'FAILED: .*scratch' "$T/out" && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq $d1 ]] \
  && ok "refused scratch delete: reported, not polled (M6)" || bad "c2 polling ($(grep -c '^fsx describe-volumes' "$LOG") describes vs $d1, rc=$RC)"
reset "$(jq -c --argjson r "$RT" '.restored=$r' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'delete-volume --volume-id fsvol-0bbbbbbbbbbbbbbb1' "$LOG" \
  && ok "accepted scratch delete: waited until gone" || bad "c2 accepted delete (rc=$RC)"

# #222 M5: AWS Backup jobs still running on the lab file systems are reported before terraform destroy
JOB='[{"BackupJobId":"bj-1","State":"RUNNING","ResourceArn":"arn:aws:fsx:us-east-1:123456789012:volume/fs-0aaaaaaaaaaaaaaaa/fsvol-0aaaaaaaaaaaaaaa1"},
      {"BackupJobId":"bj-2","State":"RUNNING","ResourceArn":"arn:aws:fsx:us-east-1:123456789012:volume/fs-0dddddddddddddddd/fsvol-0ddddddddddddddd1"}]'
reset "$(jq -c --argjson j "$JOB" '.backup_jobs=$j' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_BACKUP_POLLS=2" run lab-down.sh --yes
b=$(line_of '^backup list-backup-jobs'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$b" && -n "$f" ]] && grep -q 'AWS Backup job.*bj-1' "$T/out" && ! grep -q 'bj-2' "$T/out" && (( b < f )) \
  && [[ $(grep -c '^backup list-backup-jobs' "$LOG") -eq 3 ]] && grep -q 'still running after the wait' "$T/out" \
  && ! grep -q 'stop-backup-job' "$T/out" \
  && ok "running backup job on a lab volume: waited for (bounded), reported, destroy still runs (M5, #253)" \
  || bad "backup jobs (rc=$RC b=$b f=$f)"
# #253: FSx backup jobs cannot be stopped; lab-down waits for one that ends, then destroys
reset "$(jq -c --argjson j "$JOB" '.backup_jobs=$j | .backup_job_lists=2' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_BACKUP_POLLS=10" run lab-down.sh --yes
b=$(grep -n '^backup list-backup-jobs' "$LOG" | tail -1 | cut -d: -f1); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$b" && -n "$f" ]] && (( b < f )) && [[ $(grep -c '^backup list-backup-jobs' "$LOG") -eq 3 ]] \
  && grep -q 'waiting for AWS Backup job.*bj-1' "$T/out" && grep -q '^ok: f) the AWS Backup jobs on lab volumes ended' "$T/out" \
  && ok "backup job that ends: waited for, then destroy (#253)" || bad "backup job ends (rc=$RC b=$b f=$f)"
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q 'AWS Backup job' "$T/out" && ok "no running backup job: nothing reported" || bad "no backup jobs (rc=$RC)"
# --- #145: drill clones still in the SVM make terraform destroy's SVM delete fail; a2 tears them down and waits
DI=i-0eeeeeeeeeeeeeeee; DV=fsvol-0ddddddddddddddd1; DN=drl_0eeeeeeeeeeeeeeee_app01_data
DRILL() { jq -c --arg v "$DV" --arg n "$DN" '.drill_clones=[[$v,$n,"vu-d"]]' <<<"$FULL"; }
TD='lambda invoke.*"action":"teardown","instanceId":"i-0eeeeeeeeeeeeeeee"'
reset "$FULL"; run lab-down.sh --dry-run
b=$(grep -n -m1 '^b) ' "$T/out" | cut -d: -f1); a2=$(grep -n -m1 '^a2) ' "$T/out" | cut -d: -f1); c=$(grep -n -m1 '^c) ' "$T/out" | cut -d: -f1)
[[ -n "$b" && -n "$a2" && -n "$c" ]] && (( b < a2 && a2 < c )) && grep -q 'non-root volumes' "$T/out" && [[ ! -s "$LOG" ]] \
  && ok "#145 dry-run: a2 between b and c, f names the non-root volumes" || bad "#145 dry-run order (b=$b a2=$a2 c=$c)"
# an active drill: torn down through the orchestrator after b and before c, waited for, then destroy runs
reset "$(jq -c '.drill_lag=2' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
x=$(line_of '^drs delete-source-server'); td=$(line_of "$TD"); c=$(line_of '^lambda invoke.*lab_cleanup'); f=$(line_of '^terraform .*destroy')
[[ $RC -eq 0 && -n "$x" && -n "$td" && -n "$c" && -n "$f" ]] && (( x < td && td < c && c < f )) \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -ge 4 ]] && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && grep -q '^ok: a2) the drill clones are gone' "$T/out" \
  && ok "#145 active drill: teardown after b, waited until FSx no longer lists the clone, then destroy" \
  || bad "#145 active drill (rc=$RC x=$x td=$td c=$c f=$f)"
# an instance already gone from EC2 (not found) is torn down too
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"not-found"}' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q "$TD" "$LOG" && ok "#145 drill instance not found: torn down" || bad "#145 not found (rc=$RC)"
# the clone is still listed after the wait: FAILED, named, and terraform destroy is not run
reset "$(jq -c '.drill_lag=100' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=2" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "^FAILED: a2) drill clone volumes still present: $DN ($DV)" "$T/out" \
  && grep -q '^FAILED: f) terraform destroy not run' "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 5 ]] \
  && ok "#145 clone still listed after LAB_DOWN_POLLS: named, destroy not run, rc 1" || bad "#145 timeout (rc=$RC)"
# a drill whose instance still runs is not torn down (and not waited for); destroy is not run
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"running"}' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q '"action":"teardown"' "$LOG" && grep -q "^skipped: a2) drill of $DI: its instance is running" "$T/out" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 3 ]] && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 running drill instance: not torn down, not polled, destroy not run" || bad "#145 running (rc=$RC)"
# a clone held by a snapshot lock (#201): reported, not waited for, destroy not run
reset "$(jq -c --arg i "$DI" '.drill_held=[$i]' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^skipped: a2) teardown of the drill.*held by a snapshot lock' "$T/out" \
  && [[ $(grep -c '^fsx describe-volumes' "$LOG") -eq 3 ]] && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 clone held by a lock: reported, destroy not run" || bad "#145 held (rc=$RC)"
# teardown fails (FunctionError): FAILED, destroy not run
reset "$(jq -c --arg i "$DI" '.teardown_fails=[$i]' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a2) teardown of the drill.*ONTAP unreachable' "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 teardown fails: FAILED with the reason, destroy not run" || bad "#145 teardown fails (rc=$RC)"
# FSx cannot be read: FAILED, destroy still attempted (as before)
reset "$(jq -c '.fsx_describe_err="AccessDenied"' <<<"$(DRILL)")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a2) drill clones: fsx describe-volumes' "$T/out" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "#145 FSx unreadable: a2 FAILED, destroy still attempted" || bad "#145 fsx unreadable (rc=$RC)"
# #125: two file systems on one Lambda; the drill's clones on both are torn down by one teardown (the Lambda fans
# out) and its answer is per backend
DN2=drl_0eeeeeeeeeeeeeeee_app02_data DV2=fsvol-0ddddddddddddddd2
DRILL2() { jq -c --arg v "$DV" --arg n "$DN" --arg v2 "$DV2" --arg n2 "$DN2" '.drill_clones=[[$v,$n,"vu-d"],[$v2,$n2,"vu-e"]]
  | .vol_fs={($v2):"fs-0bbbbbbbbbbbbbbbb"} | .multi_backend=true | .clone_backend={($n2):"secondary"}' <<<"$(EXTRA_STATE)"; }
reset "$(DRILL2)"; EXTRA_ENV="$TWO_FS LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '"action":"teardown"' "$LOG") -eq 1 ]] && grep -q "$TD" "$LOG" \
  && grep -q "^ok: a2) teardown of the drill of $DI.*secondary: volume:$DN2" "$T/out" \
  && ok "two file systems: one teardown for the drill, removed clones named per backend" || bad "two fs teardown (rc=$RC)"
reset "$(jq -c --arg i "$DI" '.drill_held=[$i] | .held_backends=["secondary"]' <<<"$(DRILL2)")"; EXTRA_ENV="$TWO_FS LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "^skipped: a2) teardown of the drill of $DI.*held by a snapshot lock (secondary: $DN2: a locked snapshot)" "$T/out" \
  && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "two file systems, clone held on secondary: drill kept, backend named, destroy not run" || bad "two fs held (rc=$RC)"
# --- #253: FSx keeps listing a clone ONTAP already deleted (20+ min). After LAB_DOWN_STALE_AFTER polls, a torn-down
# drill's clone that ONTAP no longer has is deleted through FSx; anything else is only waited for.
STALEQ="lambda invoke.*\"action\":\"ontap_get\".*\"name\":\"$DN\""
reset "$(jq -c '.drill_lag=100 | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=6" run lab-down.sh --yes
q=$(line_of "$STALEQ"); d=$(line_of "^fsx delete-volume --volume-id $DV --ontap-configuration SkipFinalBackup=true")
[[ $RC -eq 0 && -n "$q" && -n "$d" ]] && (( q < d )) && grep -q "^ok: a2) $DN ($DV): ONTAP no longer has it" "$T/out" \
  && grep -q '^ok: a2) the drill clones are gone' "$T/out" && grep -q '^terraform .*destroy' "$LOG" \
  && ok "#253 stale FSx listing of a deleted clone: checked on ONTAP, deleted through FSx, destroy runs" \
  || bad "#253 stale clone (rc=$RC q=$q d=$d)"
reset "$(jq -c --arg n "$DN" '.drill_lag=100 | .drill_stale=true | .ontap_keeps=[$n]' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && grep -q "^FAILED: a2) drill clone volumes still present: $DN ($DV)" "$T/out" && ! grep -q '^terraform .*destroy' "$LOG" \
  && ok "#253 ONTAP still has the clone: not deleted through FSx, waited for, destroy not run" || bad "#253 ontap keeps (rc=$RC)"
reset "$(jq -c '.drill_lag=100 | .drill_stale=true | .clone_query_fails=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" && grep -q "a2) $DN ($DV): ONTAP not readable" "$T/out" \
  && grep -q "^FAILED: a2) drill clone volumes still present: $DN" "$T/out" \
  && ok "#253 ONTAP unreadable: nothing deleted through FSx" || bad "#253 ontap unreadable (rc=$RC)"
reset "$(jq -c '.drill_lag=100 | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=2" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && ok "#253 before LAB_DOWN_STALE_AFTER polls: ONTAP not asked, nothing deleted" || bad "#253 early (rc=$RC)"
reset "$(jq -c --arg i "$DI" '.instance_states={($i):"running"} | .drill_stale=true' <<<"$(DRILL)")"; EXTRA_ENV="LAB_DOWN_POLLS=6" run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q "$STALEQ" "$LOG" && ! grep -q "fsx delete-volume --volume-id $DV" "$LOG" \
  && ok "#253 a running drill's clone is never checked or deleted" || bad "#253 running drill (rc=$RC)"
# no drill: no teardown call, one ok line, the rest unchanged
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '"action":"teardown"' "$LOG" && grep -q '^ok: a2) no drill clones' "$T/out" \
  && ok "#145 no drill: no teardown call" || bad "#145 no drill (rc=$RC)"
# before destroy the non-root volumes are named (the SVM root is not)
reset "$(jq -c '.with_root=true' <<<"$FULL")"; run lab-down.sh --yes
n=$(grep -n -m1 '^f) non-root volumes in the lab file systems:' "$T/out" | cut -d: -f1); o=$(grep -n -m1 '^ok: f) terraform destroy' "$T/out" | cut -d: -f1)
[[ -n "$n" && -n "$o" ]] && (( n < o )) && grep -q '^f) non-root volumes.*app01_data (fsvol-0aaaaaaaaaaaaaaa1)' "$T/out" \
  && ! grep -q '^f) non-root volumes.*svm_cfg_root' "$T/out" && ok "#145 non-root volumes named before destroy, root left out" || bad "#145 volume note (n=$n o=$o)"
# destroy rejected for non-root volumes: wait for the drill clones, name the volumes, retry once
reset "$FULL"; : >"$T/failonce"
EXTRA_ENV="FAKE_TF_FAIL_ONCE=$T/failonce FAKE_TF_FAIL_MSG=Cannot_delete_storage_virtual_machine_while_it_has_non-root_volumes" run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '^terraform .*destroy' "$LOG") -eq 2 ]] && grep -q 'SVM still has non-root volumes' "$T/out" \
  && [[ $(grep -c '^f) non-root volumes in the lab file systems' "$T/out") -eq 2 ]] && grep -q '^ok: f) terraform destroy (after retry)' "$T/out" \
  && ok "#145 destroy rejected for non-root volumes: waited, named, retried once" || bad "#145 non-root retry (rc=$RC)"
# #328: the fake aws records every call it does not know; scripts often hide its exit code with || true
if [[ -s "$LOG.unhandled" ]]; then echo "FAIL calls the fake aws does not handle:"; sort -u "$LOG.unhandled" | sed 's/^/    | /'; fail=1
else echo "PASS no call the fake aws does not handle"; fi
# --- #126: a drill still launching while the teardown runs ---
JOB='[{"jobID":"drsjob-9","status":"STARTED","participatingServers":[{"sourceServerID":"s-0123456789abcdef0"}]}]'
reset "$(jq -c --argjson j "$JOB" '.jobs=$j | .job_polls=2' <<<"$FULL")"; run lab-down.sh --yes
w=$(grep -n '^drs describe-jobs' "$LOG" | tail -1 | cut -d: -f1); t=$(line_of '^drs terminate-recovery-instances')
[[ $RC -eq 0 && -n "$w" && -n "$t" ]] && (( w < t )) && [[ $(grep -c '^drs describe-jobs' "$LOG") -eq 3 ]] && grep -q 'waiting.*drsjob-9' "$T/out" \
  && ok "#126 a running DRS job is waited out before step a" || bad "#126 job wait (rc=$RC w=$w t=$t)"

reset "$(jq -c --argjson j "$JOB" '.jobs=$j' <<<"$FULL")"; EXTRA_ENV="LAB_DOWN_JOB_POLLS=3" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: a).*drsjob-9' "$T/out" && ! grep -qE '^drs (terminate|disconnect|delete)' "$LOG" \
  && ok "#126 a job that does not finish is named and its server left alone" || bad "#126 stuck job (rc=$RC)"

reset "$(jq -c --argjson j "$JOB" '.jobs=($j | .[0].participatingServers[0].sourceServerID="s-0eeeeeeeeeeeeeeee")' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && [[ $(grep -c '^drs describe-jobs' "$LOG") -eq 1 ]] && ok "#126 another server's job is ignored" || bad "#126 other job (rc=$RC)"

reset "$(jq -c '.recovery_instances=[] | .late_instances=["i-0eeeeeeeeeeeeeeee"] | .delete_conflicts=1' <<<"$FULL")"; run lab-down.sh --yes
t=$(line_of '^drs terminate-recovery-instances'); x=$(grep -n '^drs delete-source-server' "$LOG" | tail -1 | cut -d: -f1)
[[ $RC -eq 0 && -n "$t" && -n "$x" ]] && (( t < x )) && [[ $(grep -c '^drs delete-source-server' "$LOG") -eq 2 ]] \
  && ok "#126 an instance that appears late: terminated, then the delete is retried" || bad "#126 late instance (rc=$RC t=$t x=$x)"

DEP='An error occurred (DependencyViolation) when calling DeleteSecurityGroup: has a dependent object'
reset "$(jq -c --arg e "$DEP" '.delete_conflicts=99 | .errors={"ec2 delete-security-group":$e}' <<<"$FULL")"
EXTRA_ENV="LAB_DOWN_CONFLICT_RETRIES=2 LAB_DOWN_POLLS=5" run lab-down.sh --yes
[[ $RC -eq 1 ]] && grep -q '^FAILED: b)' "$T/out" && [[ $(grep -c '^drs delete-source-server' "$LOG") -eq 3 ]] \
  && [[ $(grep -c '^ec2 delete-security-group --group-id sg-0222222222222222' "$LOG") -le 2 ]] && grep -q 'source server is still' "$T/out" \
  && ok "#126 a server that stays: bounded retries, and step e does not poll" || bad "#126 stuck server (rc=$RC)"

# --- #112: what the deployment tagged is found by its tag, also when the source server IDs are lost ---
# an interrupted teardown: the DRS server is gone, its tagged snapshot and volume stayed; another server's stays
reset "$(jq -c '.agent=false | .recovery_instances=[] | .live_sids=["s-0bbbbbbbbbbbbbbbb"]
  | .tagged_snapshots=[["snap-0aaaaaaaaaaaaaaaa","s-0123456789abcdef0"],["snap-0bbbbbbbbbbbbbbbb","s-0bbbbbbbbbbbbbbbb"]]
  | .tagged_volumes=["vol-0aaaaaaaaaaaaaaaa"] | .volumes=[["vol-0aaaaaaaaaaaaaaaa",8,"available"]]' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^ec2 describe-snapshots --owner-ids self --filters Name=tag:drs-fsxn:deployment,Values=drs-fsxn' "$LOG" \
  && grep -q '^ec2 delete-snapshot --snapshot-id snap-0aaaaaaaaaaaaaaaa' "$LOG" && ! grep -q 'delete-snapshot --snapshot-id snap-0bbbbbbbbbbbbbbbb' "$LOG" \
  && grep -q '^ec2 delete-volume --volume-id vol-0aaaaaaaaaaaaaaaa' "$LOG" \
  && ok "#112 tagged leftovers of a gone source server are deleted without a flag; a live server's snapshot stays" \
  || bad "#112 tagged leftovers (rc=$RC)"
# nothing tagged: nothing deleted
reset "$FULL"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -qE "$DELETES" "$LOG" && grep -q '^skipped: h2)' "$T/out" && ok "#112 nothing tagged: nothing deleted" || bad "#112 nothing tagged (rc=$RC)"
# the server list cannot be read: no snapshot is deleted
reset "$(jq -c '.agent=false | .recovery_instances=[] | .tagged_snapshots=[["snap-0aaaaaaaaaaaaaaaa","s-0123456789abcdef0"]]
  | .errors={"drs describe-source-servers":"AccessDeniedException) not authorized"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 1 ]] && ! grep -q '^ec2 delete-snapshot' "$LOG" && grep -q '^FAILED: h2)' "$T/out" \
  && ok "#112 servers unreadable: tagged snapshots are kept" || bad "#112 unreadable servers (rc=$RC)"

# --- after a failback DRS knows the server by the instance it was failed back to ---
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeeee" | .tag="APP01"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q 'disconnect-source-server --source-server-id s-0123456789abcdef0' "$LOG" \
  && grep -q '^drs delete-source-server --source-server-id s-0123456789abcdef0' "$LOG" && grep -q 'is the one for APP01' "$T/out" \
  && ok "failback: the server is found by host name when its instance is tagged for the host" || bad "failback lookup (rc=$RC)"
# #376: the instance DRS launched at the failback is terminated, after the server is deleted
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeeee" | .tag="APP01" | .instance_states={"i-0eeeeeeeeeeeeeeee":"stopped"}' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && grep -q '^ec2 terminate-instances --instance-ids i-0eeeeeeeeeeeeeeee' "$LOG" \
  && [[ "$(grep -E '^drs delete-source-server|^ec2 terminate-instances' "$LOG" | cut -d' ' -f1,2 | paste -sd,)" == "drs delete-source-server,ec2 terminate-instances" ]] \
  && ok "#376 failback: the launched instance is terminated after the server is deleted" || bad "#376 terminate (rc=$RC)"
# not tagged for the host: nothing is terminated either
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeee"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -q '^ec2 terminate-instances' "$LOG" && ok "#376 a same-named server not tagged for the host is not terminated" || bad "#376 untagged terminate (rc=$RC)"
# not tagged for the host: another deployment's server of that name is left alone
reset "$(jq -c '.server_iid="i-0eeeeeeeeeeeeeee"' <<<"$FULL")"; run lab-down.sh --yes
[[ $RC -eq 0 ]] && ! grep -qE '^drs (disconnect|delete)-source-server' "$LOG" && grep -q 'left alone' "$T/out" \
  && ok "failback: a same-named server whose instance is not tagged for the host is left alone" || bad "untagged same name (rc=$RC)"

exit $fail
