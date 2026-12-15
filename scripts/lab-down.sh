#!/usr/bin/env bash
# Tear the lab down in dependency order. DRS creates resources Terraform does not know about and
# they block `terraform destroy`, so each is removed first; every step tolerates "not found".
# The steps run in this order: 0, a, b, a2, c, c2, d, e, f, h, i, g (g last, so it lists what is left).
# #NNN numbers are GitHub issues of this repo; F-9 is a finding in docs/validation/evidence.md.
#   0) (#180) before anything is deleted: read the snapshot locks on every lab volume through each orchestrator
#      Lambda. A lock still running (a locked snapshot blocks deleting its volume and file system) stops the script
#      with exit 3 and nothing changed, unless --wait-locks waits it out (a lock ending within lock_max_hours of each check, #268). An unreadable
#      lock or a failed check also stops it (exit 3) unless --ignore-lock-check. No Lambda: skipped with a note.
#      Before it waits or goes on, it disables the hourly ladder-check rule (an anomaly would extend a lock, #187) and
#      the lab-only action lab_release_ladder detaches the locked snapshot ladder (#183),
#      which would otherwise keep taking new locked snapshots.
#   a) terminate DRS recovery instances of the lab source server. First (#126) wait for the server's DRS jobs (at most
#      LAB_DOWN_JOB_POLLS x LAB_DOWN_SLEEP, default 40 min): a drill still launching has no recovery instance yet. A
#      ConflictException in step b runs a again (at most LAB_DOWN_CONFLICT_RETRIES times)
#   b) disconnect + delete the DRS source server of the lab instance, then remove the post-launch action id that
#      configure-drs.sh saved for it (scripts/.launch-action-id-<source-server-id>, #226)
#   b2) (#376) a server found by host name after a failback: terminate the instance DRS launched, so the lab VPC can go
#   a2) (#145) drill clones drl_<instance>_* on the lab file systems: the orchestrator tears a drill down when its
#      instance terminates, but that is event driven and asynchronous, and a clone still in the SVM makes the SVM
#      delete in terraform destroy fail. For each drill whose instance is gone (terminated, shutting down or not
#      found), invoke the orchestrator teardown once (it tears the drill down on every file system), then wait (LAB_DOWN_POLLS x
#      LAB_DOWN_SLEEP) until FSx no longer lists the clones. Clones still listed stop step f (terraform destroy is not
#      run) and are named. Teardown checks the drill marker before it deletes. #253: FSx keeps listing a volume deleted
#      through ONTAP for 20+ minutes; after LAB_DOWN_STALE_AFTER polls (default 3) a torn-down drill's clone that
#      ONTAP no longer has (read through the orchestrator's ontap_get) is deleted through FSx.
#   c) Lambda lab_cleanup (a consistency group, or a deleted drill clone still in the recovery queue,
#      blocks FSx volume deletion)
#   c2) (#186) delete scratch FSx volumes drsfsxn_rt_* left by backup-restore-test.sh on the lab file systems
#   d) delete SSM parameters under <prefix>/host, /disks, /onboarding, /ladder (ladder_check samples) and /backup
#   e) delete the DRS default replication/conversion security groups in the lab VPC; a DependencyViolation
#      (replication ENIs draining) is polled (LAB_DOWN_POLLS x LAB_DOWN_SLEEP) before falling back to "retry later"
#   f) terraform destroy, after naming the non-root volumes left in the lab file systems (#145); if it fails and
#      the VPC is known, step e runs once more and destroy is retried once. A failure on the SVM's non-root volumes
#      first waits for the drill clones again (as in a2).
#   h) delete exactly the EBS snapshot ids DRS reported for the lab source server (collected before step b with
#      describe-recovery-snapshots, since the server cannot name them once deleted); not-found is tolerated.
#      With --purge-orphan-snapshots, also delete every self-owned snapshot tagged AWSElasticDisasterRecoveryManaged,
#      but only when the region has no DRS source servers and no recovery instances (otherwise delete nothing).
#   i) With --purge-orphan-volumes, delete every DRS-tagged EBS volume that is `available` (not attached), under the
#      same guard as the snapshot purge: only when the region has no DRS source servers and no recovery instances.
#      (DRS often removes such a volume itself after a delay, F-9; this only speeds that up.)
#   g) LIST (never delete) leftover DRS-tagged EBS volumes and snapshots (runs after h and i, so it shows what remains)
# Everything is derived from the lab Terraform outputs; nothing else is ever targeted.
# Exit codes: 0 done, 1 a step failed, 2 refused (no --yes, bad arguments, region mismatch), 3 stopped by a lock.
set -euo pipefail
usage() {
  cat <<USAGE
Usage: $0 [--yes] [--dry-run] [--region <region>] [--purge-orphan-snapshots] [--purge-orphan-volumes]
         [--wait-locks] [--ignore-lock-check] [--extra-host <instance-id>[:<consistency-group>]]...
  --yes        confirm the destructive teardown (or set CONFIRM=yes)
  --dry-run    print the planned steps and resolved names; call no aws/terraform command
  --region     AWS region (default: REGION, Terraform output, AWS_REGION)
  --purge-orphan-snapshots
               also delete DRS-tagged snapshots left by earlier runs, only if the region has no DRS
               source servers and no recovery instances (needs a region); never done without this flag
  --extra-host <instance-id>[:<consistency-group>]
               also tear down another onboarded host: its DRS recovery instances and source server, its snapshots
               and (when given) its consistency group. Repeatable. Only the instances you name are touched.
  --purge-orphan-volumes
               also delete DRS-tagged EBS volumes in state "available" (not attached), under the same guard
               (no DRS source servers, no recovery instances, needs a region); never done without this flag
  --wait-locks wait for unexpired snapshot locks on the lab volumes to run out (each at most lock_max_hours), then
               tear down; without it a running lock stops the script (exit 3) before anything is deleted. It stops
               instead when the ladder could not be detached, and after twice lock_max_hours in all
  --ignore-lock-check
               go on when the lock check itself fails (terraform destroy then fails on a locked volume)
Without --yes the plan is printed and the script exits 2. Terraform outputs come from TF_DIR (default examples/lab).
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
YES=false DRY=false PURGE=false PURGE_VOL=false WAIT_LOCKS=false IGNORE_LOCKS=false EXTRA_INSTS=() EXTRA_CGS=()
[[ "${CONFIRM:-}" == yes ]] && YES=true
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --yes) YES=true; shift ;;
    --dry-run) DRY=true; shift ;;
    --purge-orphan-snapshots) PURGE=true; shift ;;
    --purge-orphan-volumes) PURGE_VOL=true; shift ;;
    --wait-locks) WAIT_LOCKS=true; shift ;;
    --ignore-lock-check) IGNORE_LOCKS=true; shift ;;
    --extra-host)
      [[ $# -ge 2 && -n "$2" ]] || bad "--extra-host needs <instance-id>[:<consistency-group>]"
      xi="${2%%:*}"; xc=""; [[ "$2" == *:* ]] && xc="${2#*:}"
      [[ "$xi" =~ ^i-[0-9a-f]{8,17}$ ]] || bad "invalid instance id '$xi' in --extra-host"
      [[ -z "$xc" || "$xc" =~ ^[A-Za-z0-9_]+$ ]] || bad "invalid consistency group '$xc' in --extra-host"
      EXTRA_INSTS+=("$xi"); [[ -n "$xc" ]] && EXTRA_CGS+=("$xc"); shift 2 ;;
    --region) [[ $# -ge 2 && -n "$2" ]] || bad "--region needs a value"; REGION="$2"; shift 2 ;;
    *) bad "unknown argument '$1'" ;;
  esac
done

CG=cg_app01
# print_plan: the steps and names, for --dry-run and for a run without --yes. It calls no aws/terraform command:
# names come from the environment or are shown as their Terraform output.
print_plan() {
  local region="${REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
  local tfd="${TF_DIR:-examples/lab}"
  echo "lab-down plan (Terraform dir: $tfd)"
  echo "region:               ${region:-(terraform output region)}"
  echo "lab instance:         (terraform output source_instance_id)"
  echo "lab VPC:              (terraform output vpc_id)"
  echo "orchestrator Lambda:  ${DRS_FSXN_FN:-(terraform output orchestrator_function)}"
  echo "SSM prefix:           ${DRS_FSXN_PREFIX:-(terraform output param_prefix)}"
  echo "consistency group:    $CG"
  echo "other lab sources:    (terraform output sources); same steps a, b, h as the lab source, and step c for" \
    "cg_<host> (none in the one-volume layout, #196)"
  ((${#EXTRA_INSTS[@]})) && echo "extra hosts:          ${EXTRA_INSTS[*]}" \
    "(same steps a, b, h as the lab source; consistency groups: ${EXTRA_CGS[*]:-none})"
  echo "0) check snapshot locks on the lab volumes (each lab file system, through the orchestrator Lambda);" \
    "a running lock stops here unless --wait-locks;"
  echo "   then it disables the hourly ladder-check rule, lab_release_ladder detaches the locked snapshot ladder and"
  echo "   lab-down waits out the remaining locks"
  echo "a) wait for running DRS jobs of the lab source server, then terminate its recovery instances"
  echo "b) disconnect and delete the DRS source server of the lab instance" \
    "(and its saved launch action id, .launch-action-id-<source-server-id>)"
  echo "a2) drill clones drl_* on the lab file systems: orchestrator teardown for each drill whose instance is gone,"
  echo "    then wait until FSx no longer lists them (one ONTAP no longer has is deleted through FSx after"
  echo "    LAB_DOWN_STALE_AFTER polls); clones still listed stop step f (terraform destroy)"
  echo "c) Lambda lab_cleanup for consistency group $CG (only if the Lambda exists;" \
    "a source on a second file system names that file system, Terraform output host_backends)"
  echo "c2) delete scratch FSx volumes drsfsxn_rt_* (left by backup-restore-test.sh) on the lab file systems" \
    "(Terraform output fsx_file_system_ids)"
  echo "d) delete SSM parameters under <prefix>/host, /disks, /onboarding, /ladder and /backup" \
    "(every file system's prefix, Terraform outputs backends and host_backends)"
  echo "e) delete DRS default Replication/Conversion Server security groups in the lab VPC"
  echo "f) wait (at most LAB_DOWN_BACKUP_POLLS polls) for AWS Backup jobs running on lab volumes (they cannot be stopped)"
  echo "   name the non-root volumes left in the lab file systems, then terraform destroy (if it fails, retry step e"
  echo "   once, or wait for the drill clones when the SVM still has non-root volumes, then destroy once more);"
  echo "   an air-gapped backup vault is left out of Terraform first (it cannot be deleted before its minimum"
  echo "   retention) and named"
  echo "h) delete the EBS snapshots DRS reported for the lab source server (collected before step b)"
  echo "h2) delete DRS snapshots and unattached volumes tagged drs-fsxn:deployment=<name_prefix> whose source server is gone"
  $PURGE && echo "h) --purge-orphan-snapshots: delete DRS-tagged snapshots of earlier runs" \
    "only if the region has no DRS source servers and no recovery instances"
  $PURGE_VOL && echo "i) --purge-orphan-volumes: delete DRS-tagged EBS volumes in state available" \
    "only if the region has no DRS source servers and no recovery instances"
  echo "g) list (never delete) leftover EBS volumes/snapshots tagged AWSElasticDisasterRecoveryManaged"
}
if $DRY; then
  print_plan
  echo "dry-run: nothing was called"
  exit 0
fi
if ! $YES; then
  print_plan
  echo "refusing to run: this is destructive; pass --yes (or CONFIRM=yes), or --dry-run" >&2
  exit 2
fi

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TF_DIR="${TF_DIR:-$HERE/../examples/lab}"
# Terraform needs init to read outputs/state; do it first (a missing .terraform must not look like "already destroyed").
if [[ -d "$TF_DIR" && ! -d "$TF_DIR/.terraform" ]]; then
  terraform -chdir="$TF_DIR" init -input=false >/dev/null 2>&1 \
    || { echo "FAILED: terraform init in $TF_DIR failed; cannot read state or outputs" >&2; exit 1; }
fi
EXPLICIT_REGION="${REGION:-}"   # --region / REGION, before common.sh merges in the Terraform output
. "$HERE/common.sh"
# terraform destroy always uses the Terraform region: an explicit region that differs would clean the wrong one.
TF_REGION="$(tf_out_opt region)"
if [[ -n "$EXPLICIT_REGION" && -n "$TF_REGION" && "$EXPLICIT_REGION" != "$TF_REGION" ]]; then
  echo "lab-down: --region/REGION '$EXPLICIT_REGION' differs from the Terraform region '$TF_REGION';" \
    "terraform destroy would act in '$TF_REGION'. Nothing was changed; drop --region or use the same region." >&2
  exit 2
fi

# Step reporting. A failed step is recorded in FAILS and makes the script exit 1 at the end; every other step goes on.
ok() { echo "ok: $*"; }
skipped() { echo "skipped: $*"; }
FAILS=() RETRY=false
failed() { echo "FAILED: $1"; FAILS+=("$2"); }   # <message> <step-letter>
NOTFOUND='NotFound|does not exist|not found|ParameterNotFound|ResourceNotFoundException|No state file'
# aws_try <cmd...>: stdout -> AOUT, stderr -> AERR, status -> ARC (never aborts the script)
aws_try() {
  local e; e="$(mktemp)"; ARC=0
  AOUT="$("$@" 2>"$e")" || ARC=$?
  AERR="$(tr '\n' ' ' <"$e")"; rm -f "$e"
}
is_notfound() { grep -Eiq "$NOTFOUND" <<<"$AERR"; }
# aout_list <array name>: the JSON list of strings in AOUT (an aws_try with --output json) into the array; 1 when AOUT
# is not a list. #285: with --output text the CLI applies --query once per page and prints a line per page, so
# `read -a` saw only the first page; with JSON it applies the query to all pages together.
aout_list() {
  local -n _list="$1"
  _list=()
  jq -e 'type == "array"' <<<"$AOUT" >/dev/null 2>&1 || return 1
  mapfile -t _list < <(jq -r '.[] | select(. != null) | tostring' <<<"$AOUT")
}
# step_result <label> <step-letter> <done-msg>: classify the last aws_try
step_result() {
  if [[ $ARC -eq 0 ]]; then ok "$1 $3"; return 0; fi
  if is_notfound; then skipped "$1 not found ($AERR)"; return 0; fi
  failed "$1 ($AERR)" "$2"; return 1
}
# forget_launch_action <source-server-id>: remove the post-launch action id configure-drs.sh saved for the server
# (#226). Called only for a server this run deleted or found already gone: another file may belong to an existing
# server onboarded from the same checkout.
forget_launch_action() {
  [[ "$1" =~ ^s-[0-9a-f]+$ ]] || return 0
  local f="${ACTION_ID_DIR:-$HERE}/.launch-action-id-$1"
  [[ -e "$f" ]] || return 0
  if rm -f "$f"; then ok "b) removed the saved launch action id $f"
  else skipped "b) could not remove the saved launch action id $f; delete it by hand"; fi
}
# cg_name_of <host>: the consistency group of a host, cg_<host> in lower case with "-" as "_"
cg_name_of() { printf 'cg_%s' "$(tr '[:upper:]-' '[:lower:]_' <<<"$1")"; }

SRC="$(tf_out_opt source_instance_id)"
VPC="$(tf_out_opt vpc_id)"
# Every lab source (Terraform output "sources", hostname -> instance id). The primary keeps the classic steps; the
# others are torn down exactly like --extra-host <instance-id>:cg_<host>. Consistency groups follow cg_<host>.
LAB_HOST="$(tf_out_opt source_hostname)"
[[ -n "$LAB_HOST" ]] && CG="$(cg_name_of "$LAB_HOST")"
LAB_SOURCES="$( { [[ -d "$TF_DIR" ]] && tf_out_json sources 2>/dev/null; } || true)"
# #125: one orchestrator Lambda serves every lab file system; each has a registry name (Terraform outputs
# backends, host_backends .backend) and an SSM prefix. A *target* is "<function>|<registry name>" (the name is
# empty in the single form): invoke_target sends the request to the function with "backend" set. CG_TGT maps each
# consistency group to the target of its file system, FS_TGT each file system id; PREFIXES lists every prefix to
# clean. Without those outputs there is one target (FN|) and one prefix.
declare -A CG_TGT=() FS_TGT=()
PREFIXES=("${PREFIX%/}")
LAB_BACKENDS="$( { [[ -d "$TF_DIR" ]] && tf_out_json backends 2>/dev/null; } || true)"
jq -e 'type == "object"' <<<"$LAB_BACKENDS" >/dev/null 2>&1 || LAB_BACKENDS='{}'
while IFS=$'\t' read -r _n _pf _fs; do
  [[ -n "$_n" ]] || continue
  _pf="${_pf%/}"; [[ -z "$_pf" || " ${PREFIXES[*]} " == *" $_pf "* ]] || PREFIXES+=("$_pf")
  [[ -z "$_fs" ]] || FS_TGT["$_fs"]="$FN|$_n"
done < <(jq -r 'to_entries[] | [.key, (.value.param_prefix // ""), (.value.file_system_id // "")] | @tsv' <<<"$LAB_BACKENDS")
unset _n _pf _fs
declare -A EXTRA_HOST=()   # instance id -> host name, for the lab sources found in Terraform
register_host_backend() { # <host> <consistency-group>
  local hb fn pf fs be; hb="$(host_backend "$1")"; [[ -n "$hb" ]] || return 0
  fn="$(jq -r '.function' <<<"$hb")"; pf="$(jq -r '.param_prefix' <<<"$hb")"; pf="${pf%/}"
  fs="$(jq -r '.fsx_file_system_id // empty' <<<"$hb")"; be="$(jq -r '.backend // empty' <<<"$hb")"
  CG_TGT["$2"]="$fn|$be"
  [[ -z "$fs" ]] || FS_TGT["$fs"]="$fn|$be"
  [[ " ${PREFIXES[*]} " == *" $pf "* ]] || PREFIXES+=("$pf")
}
[[ -n "$LAB_HOST" ]] && register_host_backend "$LAB_HOST" "$CG"
if jq -e 'type == "object"' <<<"$LAB_SOURCES" >/dev/null 2>&1; then
  while IFS=$'\t' read -r xh xi; do
    register_host_backend "$xh" "$(cg_name_of "$xh")"
    [[ "$xi" =~ ^i-[0-9a-f]{8,17}$ && "$xi" != "$SRC" ]] || continue
    [[ " ${EXTRA_INSTS[*]+"${EXTRA_INSTS[*]}"} " == *" $xi "* ]] && continue
    EXTRA_INSTS+=("$xi"); EXTRA_CGS+=("$(cg_name_of "$xh")"); EXTRA_HOST["$xi"]="$xh"
  done < <(jq -r 'to_entries[] | [.key, .value] | @tsv' <<<"$LAB_SOURCES")
fi
# lab_targets: TARGETS = every target of the lab, once each: FN with each registry name of the backends output
# (FN| without one), then each CG_TGT value.
lab_targets() {
  local t n
  TARGETS=()
  while read -r n; do [[ -n "$n" ]] && TARGETS+=("$FN|$n"); done < <(jq -r 'keys[]' <<<"$LAB_BACKENDS")
  ((${#TARGETS[@]})) || TARGETS=("$FN|")
  for t in ${CG_TGT[@]+"${CG_TGT[@]}"}; do
    [[ " ${TARGETS[*]} " == *" $t "* ]] || TARGETS+=("$t")
  done
}
# target_label <target>: "function" or "function (registry name)" for messages
target_label() { local f="${1%%|*}" b="${1#*|}"; printf '%s' "$f${b:+ ($b)}"; }
# invoke_target <target> '<json>': invoke_lambda on the target's function, with "backend" when it has a name
invoke_target() { ( FN="${1%%|*}"; BACKEND="${1#*|}"; invoke_lambda "$(with_backend "$2")" ); }
CAN_AWS=true
if [[ -z "$REGION" ]]; then
  CAN_AWS=false
  skipped "no region (no Terraform outputs): AWS steps;" "pass --region <region> (or set AWS_REGION) to run them"
fi
PREFIX="${PREFIX%/}"
echo "lab-down: region=${REGION:-none} instance=${SRC:-none} vpc=${VPC:-none}" \
  "function=${FN:-none} prefix=${PREFIX:-none}"

if $CAN_AWS; then
  aws_try aws sts get-caller-identity --query Arn --output text
  if [[ $ARC -ne 0 ]]; then
    echo "ERROR: AWS credentials are not valid or expired (sts get-caller-identity failed);" \
      "nothing was changed" >&2
    exit 1
  fi
fi

# 0) #180: snapshot locks. Locks are read through each file system's orchestrator Lambda (read-only ontap_get).
# jq "epoch": an ONTAP time (YYYY-MM-DDTHH:MM:SS, optional fraction, Z or +-HH[:]MM) -> epoch seconds; any other
# text is an error ("unreadable lock time").
LOCK_TS_JQ='def epoch:
  ([capture("^(?<d>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\\.[0-9]+)?(?<z>Z|[+-][0-9]{2}:?[0-9]{2})$")]
    | if length == 0 then error("unreadable lock time") else .[0] end) as $m
  | ($m.d + "Z" | fromdateiso8601)
    - (if $m.z == "Z" then 0
       else (($m.z[1:3] | tonumber) * 3600 + ($m.z[-2:] | tonumber) * 60) * (if $m.z[0:1] == "+" then 1 else -1 end)
       end);'
# STEP0_CHANGED: what release_ladder already changed, so a stop after it does not claim that nothing was (#222).
STEP0_CHANGED=()
RELEASE_FAILED=()  # #319: file systems whose ladder could not be detached (skipped with --ignore-lock-check)
lock_stop() {
  if ((${#STEP0_CHANGED[@]})); then
    echo "lab-down: $*; already done: $(IFS=';'; echo "${STEP0_CHANGED[*]}" | sed 's/;/; /g'); nothing else was" \
      "changed" >&2
  else
    echo "lab-down: $*; nothing was changed" >&2
  fi
  exit 3
}
# latest_lock <target> <error-file>: prints the latest lock expiry (epoch, 0 = none) of every snapshot on the file
# system; returns 1 when the check failed (the reason is in <error-file>) and 2 when a lock could not be read.
latest_lock() {
  local tgt="$1" ef="$2" vols reqs snaps n
  local list_volumes='{"action":"ontap_get","requests":[{"path":"/storage/volumes","params":{"fields":"uuid,name"}}]}'
  vols="$(invoke_target "$tgt" "$list_volumes" 2>"$ef")" || return 1
  jq -e 'type == "array" and (.[0] | type == "object" and has("records"))' <<<"$vols" >/dev/null 2>&1 \
    || { echo "unexpected volume list: ${vols:0:200}" >"$ef"; return 1; }
  # One ontap_get with a snapshot-list request per volume.
  reqs="$(jq -c '{action: "ontap_get", requests: [.[0].records[]?
    | {path: ("/storage/volumes/" + .uuid + "/snapshots"), params: {fields: "name,snaplock_expiry_time"}}]}' \
    <<<"$vols")"
  n="$(jq '.requests | length' <<<"$reqs")"
  [[ "$n" -gt 0 ]] || { echo 0; return 0; }
  snaps="$(invoke_target "$tgt" "$reqs" 2>"$ef")" || return 1
  jq -e --argjson n "$n" 'type == "array" and length == $n and all(.[]; type == "object" and has("records"))' \
    <<<"$snaps" >/dev/null 2>&1 || { echo "unexpected snapshot lists: ${snaps:0:200}" >"$ef"; return 1; }
  # The latest expiry; an unreadable one (-1) makes the whole answer "bad" (return 2).
  jq -r "$LOCK_TS_JQ"' [.[].records[]? | .snaplock_expiry_time // empty | (try epoch catch -1)]
    | if any(. == -1) then "bad" else (max // 0) end' <<<"$snaps" \
    | { read -r v; [[ "$v" == bad ]] && return 2; echo "$v"; }
}
# lock_check: sets LOCK_UNTIL (epoch, 0 = none), LOCK_UNVERIFIED and LOCK_NO_FN (Lambdas that do not exist);
# exits 3 on a failed check unless --ignore-lock-check. Each Lambda is looked up once, each file system checked.
lock_check() {
  local t f lf v rc ef err
  local -A fn_seen=() fn_bad=()
  lab_targets
  LOCK_UNTIL=0 LOCK_UNVERIFIED=() LOCK_NO_FN=()
  for t in "${TARGETS[@]}"; do
    f="${t%%|*}"; lf="$(target_label "$t")"
    [[ -n "$f" ]] || continue
    # Each Lambda is looked up once per check; a failed lookup (skipped with --ignore-lock-check) marks every file
    # system it serves as not verified without asking again.
    if [[ -z "${fn_seen[$f]:-}" ]]; then
      fn_seen["$f"]=1
      aws_try aws lambda get-function --function-name "$f" --query Configuration.FunctionName --output text
      if [[ $ARC -ne 0 ]]; then
        if is_notfound; then
          skipped "0) lock check: Lambda $f does not exist, so the snapshot ladder may still be attached and keep" \
            "locking new snapshots. If terraform destroy then fails on an FSx volume, detach it first from the ONTAP" \
            "CLI (volume modify -vserver <svm> -volume <vol> -snapshot-policy none, and snapshot policy none on any" \
            "consistency group), wait until the last lock runs out (at most lock_max_hours) and rerun"
          LOCK_NO_FN+=("$f")
        else
          $IGNORE_LOCKS || lock_stop "lock check on $f failed ($AERR); pass --ignore-lock-check to go on anyway"
          skipped "0) lock check on $f failed ($AERR); --ignore-lock-check"
          fn_bad["$f"]=1
        fi
      fi
    fi
    if [[ -n "${fn_bad[$f]:-}" || " ${LOCK_NO_FN[*]+"${LOCK_NO_FN[*]}"} " == *" $f "* ]]; then
      LOCK_UNVERIFIED+=("$lf"); continue
    fi
    ef="$(mktemp)"; rc=0; v="$(latest_lock "$t" "$ef")" || rc=$?
    err="$(tr '\n' ' ' <"$ef" | cut -c1-300)"; rm -f "$ef"
    if [[ $rc -ne 0 ]]; then
      local why="the ONTAP read failed${err:+: $err}"; [[ $rc -eq 2 ]] && why="a snapshot lock could not be read"
      $IGNORE_LOCKS && { skipped "0) lock check on $lf: $why; --ignore-lock-check"; LOCK_UNVERIFIED+=("$lf"); continue; }
      lock_stop "lock check on $lf: $why; pass --ignore-lock-check to go on anyway"
    fi
    if (( v > LOCK_UNTIL )); then LOCK_UNTIL=$v; fi
  done
  return 0
}
# release_ladder: lab_release_ladder on every file system whose Lambda exists (even if its lock check failed);
# exits 3 on failure unless --ignore-lock-check. The ladder-check rule is disabled once per Lambda.
release_ladder() {
  local t f lf err
  local -A rule_done=()
  lab_targets
  for t in "${TARGETS[@]}"; do
    f="${t%%|*}"; lf="$(target_label "$t")"
    [[ -n "$f" && " ${LOCK_NO_FN[*]+"${LOCK_NO_FN[*]}"} " != *" $f "* ]] || continue
    if [[ -z "${rule_done[$f]:-}" ]]; then
    rule_done["$f"]=1
      # #187: the hourly ladder_check can extend (freeze) a lock on an anomaly; stop it before waiting out the locks.
      # The module names the rule after the function (<name_prefix>-orchestrator -> <name_prefix>-ladder-check).
      local rule="${f%-orchestrator}-ladder-check"
      aws_try aws events disable-rule --name "$rule"
      if [[ $ARC -eq 0 ]]; then
        ok "0) ladder-check rule $rule disabled (no anomaly freeze while the locks run out)"
        STEP0_CHANGED+=("ladder-check rule $rule disabled")
      else
        # #222 (#202 review): the ladder is still released below (the locks must run out), so the rule that keeps
        # running reports the detached ladder as drift.
        skipped "0) ladder-check rule $rule not disabled ($AERR);" \
          "an anomaly could extend a lock by up to lock_max_hours, and once the ladder is detached each hourly" \
          "ladder_check sends a LADDER DRIFT alert for every lab host until terraform destroy removes the Lambda"
      fi
    fi
    if err="$(invoke_target "$t" '{"action":"lab_release_ladder"}' 2>&1 >/dev/null)"; then
      ok "0) lab_release_ladder on $lf: snapshot ladder detached (no new locked snapshots)"
      STEP0_CHANGED+=("snapshot ladder detached by $lf")
    else
      $IGNORE_LOCKS && { skipped "0) lab_release_ladder on $lf failed; --ignore-lock-check"; RELEASE_FAILED+=("$lf"); continue; }
      lock_stop "lab_release_ladder on $lf failed ($(tr '\n' ' ' <<<"$err" | cut -c1-300));" \
        "the ladder would keep locking new snapshots. Pass --ignore-lock-check to go on anyway"
    fi
  done
}
if $CAN_AWS && [[ -n "$FN" ]]; then
  CAP_H="$(tf_out_opt lock_max_hours)"; [[ "$CAP_H" =~ ^[0-9]+$ ]] || CAP_H=840
  # ONTAP judges expiry by its own compliance clock: treat a lock as running until a margin past its time.
  LOCK_MARGIN="${LAB_DOWN_LOCK_MARGIN:-300}"
  lock_running() { (( LOCK_UNTIL > 0 && LOCK_UNTIL + LOCK_MARGIN > $(date -u +%s) )); }
  lock_gate() { # stop now when the running lock cannot be waited out
    # #268: measured from this check, not from lab-down's start. A drill that passes during the wait extends its
    # restore point's lock to that moment + lock_max_hours; only a lock beyond now + lock_max_hours is wrong.
    local until_txt deadline=$(( $(date -u +%s) + CAP_H * 3600 ))
    until_txt="$(epoch_iso "$LOCK_UNTIL")"
    if (( LOCK_UNTIL > deadline )); then
      lock_stop "a snapshot is locked until $until_txt, longer than lock_max_hours ($CAP_H h) from now;" \
        "check the lock settings"
    fi
    $WAIT_LOCKS || lock_stop "a lab snapshot is locked until $until_txt" \
      "(a locked snapshot blocks deleting its volume); rerun ${LOCK_MARGIN}s after that," \
      "or pass --wait-locks (it stops the lab's snapshot ladder first)"
    # #319: a ladder that is still attached keeps taking locked snapshots, each within the cap, so the wait would never
    # end. And no wait lasts beyond twice lock_max_hours: one lock, plus one extension by a drill that passes during
    # the wait (#268), each end within lock_max_hours of the check that sees it.
    if ((${#RELEASE_FAILED[@]})); then
      lock_stop "a lab snapshot is locked until $until_txt and the ladder on ${RELEASE_FAILED[*]} could not be" \
        "detached, so it keeps locking new snapshots and --wait-locks would never end; fix lab_release_ladder first"
    fi
    WAIT_DEADLINE="${WAIT_DEADLINE:-$(( $(date -u +%s) + 2 * CAP_H * 3600 + LOCK_MARGIN ))}"
    if (( $(date -u +%s) > WAIT_DEADLINE )); then
      lock_stop "still waiting for snapshot locks after twice lock_max_hours ($CAP_H h); a lock keeps being renewed" \
        "(a drill or the ladder); check the lab's snapshot policies"
    fi
    return 0
  }
  lock_check
  if lock_running; then lock_gate; fi
  # #183: the ladder policy keeps taking locked snapshots; detach it (lab-only action) so the locks run out.
  release_ladder
  if ! lock_running; then lock_check; fi  # a snapshot taken just before the release
  while lock_running; do
    lock_gate
    echo "0) waiting: a lab snapshot is locked until $(epoch_iso "$LOCK_UNTIL")"
    sleep "${LAB_DOWN_LOCK_SLEEP:-${LAB_DOWN_SLEEP:-60}}"
    lock_check
  done
  if ((${#LOCK_UNVERIFIED[@]})); then
    skipped "0) lock check not verified on: ${LOCK_UNVERIFIED[*]}"
  else
    ok "0) lock check: no running snapshot lock on the lab volumes"
  fi
elif $CAN_AWS; then
  skipped "0) lock check: no orchestrator function known"
fi

SNAPS=() ALL_SIDS=() SERVER_LEFT=false
FB_INSTS=()   # instances DRS launched at a failback (found by host name): terminated after step b (#376)
# job_wait <source-server-id>: (#126) wait (at most LAB_DOWN_JOB_POLLS polls; a launch can take 30 minutes) until no DRS
# job of the server is PENDING or STARTED. Returns 1, naming the jobs, when they do not finish.
job_wait() {
  local n=0 jobs=""
  while :; do
    aws_try aws drs describe-jobs --output json
    if [[ $ARC -eq 0 ]]; then
      jobs="$(jq -r --arg s "$1" '[.items[]? | select(.status == "PENDING" or .status == "STARTED")
        | select(any(.participatingServers[]?; .sourceServerID == $s)) | .jobID] | join(" ")' <<<"$AOUT" 2>/dev/null)" \
        || { ARC=1 AERR="unreadable answer: $(head -c 200 <<<"$AOUT")"; }
    fi
    if [[ $ARC -ne 0 ]]; then
      is_notfound || failed "a) drs describe-jobs ($AERR)" a
      return 0
    fi
    [[ -n "$jobs" ]] || return 0
    (( n < ${LAB_DOWN_JOB_POLLS:-240} )) || break
    (( n > 0 )) || echo "a) waiting for DRS job $jobs on $1 to finish (a drill or recovery still launching)"
    n=$((n + 1)); sleep "${LAB_DOWN_SLEEP:-10}"
  done
  failed "a) DRS job $jobs on $1 is still running; rerun lab-down when it has finished" a
  return 1
}
# recovery_down <source-server-id>: step a, terminate the server's recovery instances and wait until they are gone
recovery_down() {
  aws_try aws drs describe-recovery-instances --filters "sourceServerIDs=$1" \
    --query 'items[].recoveryInstanceID' --output json
  if [[ $ARC -eq 0 ]] && ! aout_list RID_ARR; then
    ARC=1 AERR="unreadable answer: $(head -c 200 <<<"$AOUT")"
  fi
  if [[ $ARC -ne 0 ]]; then
    step_result "a) describe-recovery-instances" a "" || true
  else
    if [[ ${#RID_ARR[@]} -eq 0 ]]; then
      skipped "a) recovery instances: none for $1"
    else
      aws_try aws drs terminate-recovery-instances --recovery-instance-ids "${RID_ARR[@]}"
      if step_result "a) terminate-recovery-instances" a "requested (${#RID_ARR[@]})"; then
        # Wait (at most LAB_DOWN_POLLS polls) until they are gone, so step b can delete the source server.
        for _ in $(seq 1 "${LAB_DOWN_POLLS:-30}"); do
          left="$(aws drs describe-recovery-instances --filters "sourceServerIDs=$1" \
            --query 'items[].recoveryInstanceID' --output text 2>/dev/null || true)"
          [[ -z "${left//None/}" ]] && break
          sleep "${LAB_DOWN_SLEEP:-10}"
        done
      fi
    fi
  fi
}
# drs_teardown <instance-id>: steps a (recovery instances), b (source server) and the snapshot collection for h.
# It runs for the lab source and for each extra host, so SRC is local here.
# A second argument names the host. After a failback DRS knows the server by the instance it was failed back to, not
# by the lab instance, so a lookup by instance finds nothing: the one live server with the host's short name, whose
# instance carries drs-fsxn:host=<host>, is taken then. Anything less certain is left alone.
drs_teardown() {
  local SRC="$1" SID="" SERVER_STATE="" LOOKUP_OK=true host="${2:-}" cand="" ctag="" servers=""   # SID: DRS source server (any state)
  if $CAN_AWS && [[ -n "$SRC" ]]; then
    aws_try aws drs describe-source-servers --filters '{}' --output json
    if [[ $ARC -ne 0 ]] && ! is_notfound; then
      failed "drs describe-source-servers ($AERR)" "lookup"; LOOKUP_OK=false
    elif [[ $ARC -eq 0 ]]; then
      servers="$AOUT"   # the next aws_try calls overwrite AOUT
      SID="$(jq -r --arg i "$SRC" '[.items[]? | select(.sourceProperties.identificationHints.awsInstanceID == $i)]
        | .[0].sourceServerID // empty' <<<"$servers")"
      if [[ -z "$SID" && -n "$host" ]]; then
        cand="$(jq -r --arg h "$(tr '[:upper:]' '[:lower:]' <<<"${host%%.*}")" '
          [.items[]? | select(((.sourceProperties.identificationHints.hostname // "") | ascii_downcase | split(".")[0]) == $h)
            | select(.dataReplicationInfo.dataReplicationState != "DISCONNECTED")]
          | if length == 1 then [.[0].sourceServerID, (.[0].sourceProperties.identificationHints.awsInstanceID // "")] | @tsv
            else empty end' <<<"$servers")"
        if [[ -n "$cand" ]]; then
          aws_try aws ec2 describe-tags --filters "Name=resource-id,Values=${cand#*$'\t'}" "Name=key,Values=drs-fsxn:host" \
            --query 'Tags[0].Value' --output text
          ctag="$(tr '[:lower:]' '[:upper:]' <<<"$AOUT")"
          if [[ $ARC -eq 0 && "$ctag" == "$(tr '[:lower:]' '[:upper:]' <<<"${host%%.*}")" ]]; then
            SID="${cand%%$'\t'*}"; FB_INSTS+=("${cand#*$'\t'}")
            echo "b) no DRS source server for $SRC; $SID is the one for $host (a failback moves it to the instance it was failed back to)"
          else
            skipped "b) a DRS server named $host exists but its instance is not tagged drs-fsxn:host=$host; left alone"
          fi
        fi
      fi
      if [[ -n "$SID" ]]; then
        SERVER_STATE="$(jq -r --arg s "$SID" \
          '.items[] | select(.sourceServerID == $s) | .dataReplicationInfo.dataReplicationState // ""' <<<"$servers")"
      fi
    fi
  fi

  # Collect the source server's own EBS snapshot ids now: once the server is deleted DRS cannot name them (step h).
  if $CAN_AWS && $LOOKUP_OK && [[ -n "$SID" ]]; then
    aws_try aws drs describe-recovery-snapshots --source-server-id "$SID" --output json
    if [[ $ARC -eq 0 ]]; then
      while IFS= read -r sn; do
        [[ "$sn" =~ ^snap-[0-9a-f]+$ ]] && SNAPS+=("$sn")
      done < <(jq -r '.items[]?.ebsSnapshots[]?' <<<"$AOUT" 2>/dev/null | sort -u)
    elif ! is_notfound; then
      failed "h) describe-recovery-snapshots $SID ($AERR); its snapshots cannot be cleaned up" h
    fi
  fi

  # #126: a drill or recovery still launching has no recovery instance yet, so wait for the server's DRS jobs
  if $CAN_AWS && $LOOKUP_OK && [[ -n "$SID" ]] && ! job_wait "$SID"; then
    SERVER_LEFT=true; ALL_SIDS+=("$SID"); return 0
  fi

  # a) recovery instances
  if ! $LOOKUP_OK; then
    skipped "a) recovery instances: source-server lookup failed"
  elif [[ -z "$SID" ]]; then
    skipped "a) recovery instances: no DRS source server for the lab instance"
  else
    recovery_down "$SID"
  fi

  # b) source server
  if ! $LOOKUP_OK; then
    skipped "b) DRS source server: lookup failed"
  elif [[ -z "$SID" ]]; then
    skipped "b) DRS source server: none for the lab instance"
  else
    # #126: a ConflictException means a job or a recovery instance still holds the server: run step a again and
    # retry, at most LAB_DOWN_CONFLICT_RETRIES times
    local retries=0 max="${LAB_DOWN_CONFLICT_RETRIES:-6}"
    while :; do
      if [[ "$SERVER_STATE" != DISCONNECTED ]]; then
        aws_try aws drs disconnect-source-server --source-server-id "$SID"
        if [[ $ARC -eq 0 ]]; then
          ok "b) disconnect-source-server $SID disconnected $SID"; SERVER_STATE=DISCONNECTED
        elif ! grep -q ConflictException <<<"$AERR" || (( retries >= max )); then
          step_result "b) disconnect-source-server $SID" b "disconnected $SID" || true
        fi
      else
        skipped "b) $SID already disconnected"
      fi
      aws_try aws drs delete-source-server --source-server-id "$SID"
      { [[ $ARC -ne 0 ]] && grep -q ConflictException <<<"$AERR" && (( retries < max )); } || break
      retries=$((retries + 1))
      echo "b) $SID is still in use (ConflictException); looking for jobs and recovery instances again ($retries/$max)"
      sleep "${LAB_DOWN_SLEEP:-10}"
      job_wait "$SID" || { SERVER_LEFT=true; ALL_SIDS+=("$SID"); return 0; }
      recovery_down "$SID"
    done
    if step_result "b) delete-source-server $SID" b "deleted source server $SID"; then
      forget_launch_action "$SID"
    else
      SERVER_LEFT=true
    fi
  fi
  [[ -z "$SID" ]] || ALL_SIDS+=("$SID")
}
drs_teardown "$SRC" "$LAB_HOST"
for x in "${EXTRA_INSTS[@]+"${EXTRA_INSTS[@]}"}"; do echo "extra host $x"; drs_teardown "$x" "${EXTRA_HOST[$x]:-}"; done

# The lab file systems (Terraform output fsx_file_system_ids). Steps a2, c2 and the volume list before f look only here.
FSX_IDS="$( { [[ -d "$TF_DIR" ]] && tf_out_json fsx_file_system_ids 2>/dev/null | jq -r '.[]' 2>/dev/null; } || true)"
# lab_volumes: LAB_VOLS = the FSx volumes of the lab file systems, one "<id> <name> <file system> <lifecycle> <svm
# root>" row each (tab separated). FSx lists the volumes ONTAP made too, such as drill clones. Returns 1 on failure.
lab_volumes() {
  aws_try aws fsx describe-volumes --filters "Name=file-system-id,Values=$(paste -sd, - <<<"$FSX_IDS")" --output json
  [[ $ARC -eq 0 ]] || return 1
  LAB_VOLS="$(jq -r '.Volumes[]? | [.VolumeId, .Name, .FileSystemId, (.Lifecycle // ""),
    (.OntapConfiguration.StorageVirtualMachineRoot // false | tostring)] | @tsv' <<<"$AOUT")"
}

# a2) (#145) drill clones. Names (orchestrator logic.py): drill_tag = drl_<instance id without "i-">, a clone is
#     <tag>_<parent volume>. A clone still in the SVM makes terraform destroy's SVM delete fail ("non-root volumes").
# drill_clones: DRILL_LEFT = one "<instance id> <file system> <volume name> <volume id>" row per drill clone the lab
# file systems still list (tab separated). Returns 1 when FSx cannot be read.
drill_clones() {
  lab_volumes || return 1
  DRILL_LEFT="$(while IFS=$'\t' read -r vid vname vfs life _; do
    [[ "$vname" =~ ^drl_([0-9a-f]{8,17})_ ]] \
      && printf 'i-%s\t%s\t%s\t%s\t%s\n' "${BASH_REMATCH[1]}" "$vfs" "$vname" "$vid" "$life"
  done <<<"$LAB_VOLS")" || true
  return 0
}
declare -A DRILL_KEPT=()   # instance id -> why its clones stay (they are not waited for)
declare -A TORN=()         # "<function>|<instance id>" already torn down (#125: one teardown per instance and Lambda)
# drill_waiting: true while a listed clone belongs to a drill that was torn down (it is going away)
drill_waiting() {
  local iid
  while IFS=$'\t' read -r iid _; do
    [[ -n "$iid" && -z "${DRILL_KEPT[$iid]+x}" ]] && return 0
  done <<<"$DRILL_LEFT"
  return 1
}
# stale_clones (#253): FSx keeps listing a volume deleted through ONTAP's REST API until it syncs (20+ minutes in
# lab run 10). For each clone still listed of a drill that was torn down and not kept (DRILL_KEPT), and not already
# DELETING in FSx: ask ONTAP, through the orchestrator's read-only ontap_get on that file system, for a volume of that
# name; only a readable answer with no such volume deletes the FSx entry. An unreadable answer deletes nothing.
declare -A STALE_TRIED=()
stale_clones() {
  local iid vfs vname vid life tgt res
  while IFS=$'\t' read -r iid vfs vname vid life; do
    [[ -n "$iid" && -z "${DRILL_KEPT[$iid]+x}" && "$life" != DELETING && -z "${STALE_TRIED[$vid]:-}" ]] || continue
    STALE_TRIED["$vid"]=1
    tgt="${FS_TGT[$vfs]:-$FN|}"
    if ! res="$(invoke_target "$tgt" "$(jq -cn --arg n "$vname" \
        '{action: "ontap_get", requests: [{path: "/storage/volumes", params: {name: $n, fields: "uuid,name"}}]}')" \
        2>/dev/null)" || ! jq -e 'type == "array" and (.[0].records | type == "array")' <<<"$res" >/dev/null 2>&1; then
      echo "a2) $vname ($vid): ONTAP not readable through $(target_label "$tgt"); waiting for FSx instead"
      continue
    fi
    jq -e '.[0].records | length == 0' <<<"$res" >/dev/null || continue   # ONTAP still has it: wait
    aws_try aws fsx delete-volume --volume-id "$vid" --ontap-configuration SkipFinalBackup=true
    if [[ $ARC -eq 0 ]]; then
      ok "a2) $vname ($vid): ONTAP no longer has it, FSx still listed it; deleted through FSx (#253)"
    else
      echo "a2) $vname ($vid): ONTAP no longer has it, but the FSx delete failed ($AERR); waiting for FSx"
    fi
  done <<<"$DRILL_LEFT"
}
# drill_wait: poll (at most LAB_DOWN_POLLS) until no torn-down drill's clone is listed; DRILL_BLOCK names what is left
DRILL_BLOCK=""
drill_wait() {
  local n=0 ok_read=true
  drill_clones || ok_read=false
  while $ok_read && drill_waiting && (( n < ${LAB_DOWN_POLLS:-30} )); do
    n=$((n + 1))
    (( n != ${LAB_DOWN_STALE_AFTER:-3} )) || stale_clones
    sleep "${LAB_DOWN_SLEEP:-10}"
    drill_clones || ok_read=false
  done
  if ! $ok_read; then
    failed "a2) drill clones: fsx describe-volumes ($AERR); terraform destroy may fail on the SVM" a2
    return 1
  fi
  DRILL_BLOCK="$(cut -f3,4 <<<"$DRILL_LEFT" | sed '/^$/d' | awk -F'\t' '{printf "%s%s (%s)", s, $1, $2; s=", "}')"
  [[ -z "$DRILL_BLOCK" ]]
}
# instance_state <instance-id>: the EC2 state, "not-found", or "unknown (<error>)"
instance_state() {
  aws_try aws ec2 describe-instances --instance-ids "$1" --query 'Reservations[].Instances[].State.Name' --output text
  if [[ $ARC -eq 0 ]]; then
    local st="${AOUT//None/}"; printf '%s' "${st:-not-found}"
  elif grep -q 'InvalidInstanceID.NotFound' <<<"$AERR"; then
    printf 'not-found'
  else
    printf 'unknown (%s)' "$AERR"
  fi
}
if [[ -z "$FSX_IDS" ]] || ! $CAN_AWS; then
  skipped "a2) drill clones: no lab file system known"
elif ! drill_clones; then
  failed "a2) drill clones: fsx describe-volumes ($AERR); terraform destroy may fail on the SVM" a2
elif [[ -z "$DRILL_LEFT" ]]; then
  ok "a2) no drill clones drl_* on the lab file systems"
else
  while IFS=$'\t' read -r iid dfs; do
    state="$(instance_state "$iid")"
    case "$state" in
      terminated|shutting-down|not-found) ;;
      *) DRILL_KEPT["$iid"]="its instance is $state"
         skipped "a2) drill of $iid: its instance is $state, so its clones stay; terminate it and rerun"
         continue ;;
    esac
    dfn="${FS_TGT[$dfs]:-$FN|}"; dfn="${dfn%%|*}"
    # #125: one teardown per instance and Lambda: the Lambda tears the drill down on every file system it serves
    [[ -z "${TORN[$dfn|$iid]:-}" ]] || continue
    TORN["$dfn|$iid"]=1
    if [[ -z "$dfn" ]]; then
      DRILL_KEPT["$iid"]="no orchestrator Lambda known"
      failed "a2) drill of $iid on $dfs: no orchestrator Lambda known to tear it down" a2
      continue
    fi
    req="$(jq -cn --arg i "$iid" '{action: "teardown", instanceId: $i}')"
    ef="$(mktemp)"
    if res="$( ( FN="$dfn"; invoke_lambda "$req" ) 2>"$ef")"; then
      # one backend: top-level held/removed; several (#125): backends.<name>.held/.removed, named per backend
      held="$(jq -r '[((.held // {}) | to_entries[] | "\(.key): \(.value)"),
        ((.backends // {}) | to_entries[] | .key as $b | (.value.held // {}) | to_entries[] | "\($b): \(.key): \(.value)")]
        | join("; ")' <<<"$res" 2>/dev/null || true)"
      if [[ -n "$held" ]]; then
        # #201: a clone with a running snapshot lock cannot be deleted until the lock runs out
        DRILL_KEPT["$iid"]="held by a snapshot lock"
        skipped "a2) teardown of the drill of $iid on $dfn: held by a snapshot lock ($held); rerun once it runs out"
      else
        ok "a2) teardown of the drill of $iid on $dfn: removed $(jq -r '[(.removed // [])[],
          ((.backends // {}) | to_entries[] | .key as $b | (.value.removed // [])[] | "\($b): \(.)")] | join(", ")
          | if . == "" then "nothing" else . end' <<<"$res" 2>/dev/null)"
      fi
    else
      DRILL_KEPT["$iid"]="teardown failed"
      failed "a2) teardown of the drill of $iid on $dfn ($(tr '\n' ' ' <"$ef" | cut -c1-300))" a2
    fi
    rm -f "$ef"
  done < <(cut -f1,2 <<<"$DRILL_LEFT" | sort -u)
  if drill_wait; then
    ok "a2) the drill clones are gone from the lab file systems"
  elif [[ -n "$DRILL_BLOCK" ]]; then
    why=""; for k in "${!DRILL_KEPT[@]}"; do why+="${why:+; }$k: ${DRILL_KEPT[$k]}"; done
    msg="a2) drill clone volumes still present: $DRILL_BLOCK (${why:-still deleting after the wait});"
    failed "$msg terraform destroy is not run, its SVM delete would be rejected" a2
  fi
fi

# c) lab_cleanup, on the file system that holds each consistency group (its target)
ALL_CGS=("$CG" "${EXTRA_CGS[@]+"${EXTRA_CGS[@]}"}")
CLEAN_FNS=("$FN")
for cgn in "${ALL_CGS[@]}"; do
  cf="${CG_TGT[$cgn]:-$FN|}"; cf="${cf%%|*}"; [[ " ${CLEAN_FNS[*]} " == *" $cf "* ]] || CLEAN_FNS+=("$cf")
done
if [[ -z "$FN" ]] || ! $CAN_AWS; then
  skipped "c) lab_cleanup: no orchestrator function known"
else
  CLEANUP_WHY="a remaining consistency group or a queued drill clone would block terraform destroy"
  for cfn in "${CLEAN_FNS[@]}"; do
    aws_try aws lambda get-function --function-name "$cfn" --query Configuration.FunctionName --output text
    if [[ $ARC -ne 0 ]]; then
      if is_notfound; then skipped "c) lab_cleanup: Lambda $cfn does not exist"
      else failed "c) lambda get-function ($AERR)" c; fi
      continue
    fi
    for cgn in "${ALL_CGS[@]}"; do
      ctgt="${CG_TGT[$cgn]:-$FN|}"
      [[ "${ctgt%%|*}" == "$cfn" ]] || continue
      cleanup_req="$(jq -cn --arg cg "$cgn" '{action:"lab_cleanup",consistencyGroup:$cg}')"
      # invoke_target exits non-zero when the call or the Lambda failed (its stderr says why)
      ARC=0; AERR="$(invoke_target "$ctgt" "$cleanup_req" 2>&1 >/dev/null)" || ARC=$?
      AERR="$(tr '\n' ' ' <<<"$AERR")"
      step_result "c) lab_cleanup" c "lab_cleanup for $cgn on $(target_label "$ctgt") ($CLEANUP_WHY)" || true
    done
  done
fi

# c2) (#186) scratch volumes drsfsxn_rt_* that backup-restore-test.sh left (an interrupted run, a failed delete)
#     block the SVM delete in terraform destroy. Only volumes with that name prefix on the lab's own file systems.
# rt_vols: describe the lab file systems; RT_LIVE = scratch volumes not yet deleting, RT_ALL = every scratch volume
rt_vols() {
  lab_volumes || return 1   # LAB_VOLS rows: id, name, file system, lifecycle, SVM root
  RT_ALL="$(awk -F'\t' 'index($2, "drsfsxn_rt_") == 1 { print $1 }' <<<"$LAB_VOLS")"
  RT_LIVE="$(awk -F'\t' 'index($2, "drsfsxn_rt_") == 1 && $4 != "DELETING" { print $1 }' <<<"$LAB_VOLS")"
}
if [[ -z "$FSX_IDS" ]] || ! $CAN_AWS; then
  skipped "c2) scratch volumes: no lab file system known"
elif ! rt_vols; then
  failed "c2) scratch volumes: fsx describe-volumes ($AERR)" c2
elif [[ -z "$RT_ALL" ]]; then
  ok "c2) no scratch volumes drsfsxn_rt_*"
else
  RT_REFUSED=" "   # scratch volumes whose delete was refused: they never go away by waiting (#222 M6)
  for v in $RT_LIVE; do
    aws_try aws fsx delete-volume --volume-id "$v" --ontap-configuration SkipFinalBackup=true
    step_result "c2) scratch volume" c2 "delete-volume $v (drsfsxn_rt_*, left by backup-restore-test.sh)" \
      || RT_REFUSED+="$v "
  done
  # rt_waiting: true while a scratch volume whose delete was accepted (or that was deleting already) is still there
  rt_waiting() { local v; for v in $RT_ALL; do [[ "$RT_REFUSED" == *" $v "* ]] || return 0; done; return 1; }
  # Wait (at most LAB_DOWN_POLLS polls) until those are gone.
  rt_vols || true
  n=0
  while [[ $ARC -eq 0 ]] && rt_waiting && (( n < ${LAB_DOWN_POLLS:-30} )); do
    n=$((n + 1))
    sleep "${LAB_DOWN_SLEEP:-10}"
    rt_vols || true
  done
  RT_WHY="a locked snapshot on one blocks its delete until the lock runs out"
  [[ "$RT_REFUSED" == " " ]] || RT_WHY="delete refused for$RT_REFUSED(see above); $RT_WHY"
  [[ $ARC -eq 0 && -z "$RT_ALL" ]] || failed "c2) scratch volumes still present: $(echo $RT_ALL) ($RT_WHY)" c2
fi

# d) SSM parameters, only under the lab's own prefixes (one per file system)
for dpfx in "${PREFIXES[@]}"; do
  if [[ -z "$dpfx" || "$dpfx" == "/" || ! "$dpfx" =~ ^/[A-Za-z0-9_./-]+$ ]] || ! $CAN_AWS; then
    skipped "d) SSM parameters: no usable lab prefix"
  else
    for sub in host disks onboarding ladder backup; do
      aws_try aws ssm get-parameters-by-path --path "$dpfx/$sub" --recursive --query 'Parameters[].Name' --output json
      if [[ $ARC -eq 0 ]] && ! aout_list NAME_ARR; then ARC=1 AERR="unreadable answer: $(head -c 200 <<<"$AOUT")"; fi
      if [[ $ARC -ne 0 ]]; then step_result "d) get-parameters-by-path $dpfx/$sub" d "" || true; continue; fi
      if [[ ${#NAME_ARR[@]} -eq 0 ]]; then skipped "d) no parameters under $dpfx/$sub"; continue; fi
      # delete-parameters takes at most 10 names per call
      for ((n = 0; n < ${#NAME_ARR[@]}; n += 10)); do
        aws_try aws ssm delete-parameters --names "${NAME_ARR[@]:n:10}"
        step_result "d) delete-parameters under $dpfx/$sub" d \
          "deleted parameters under $dpfx/$sub (batch $((n / 10 + 1)))" || true
      done
    done
  fi
done

# e) DRS default replication/conversion security groups of the lab VPC (also re-run after a failed destroy)
sg_cleanup() {
  if [[ -z "$VPC" ]] || ! $CAN_AWS; then skipped "e) DRS security groups: no lab VPC"; return; fi
  aws_try aws ec2 describe-security-groups --filters "Name=vpc-id,Values=$VPC" \
    --query 'SecurityGroups[].[GroupId,GroupName,Description]' --output json
  if [[ $ARC -ne 0 ]]; then step_result "e) describe-security-groups" e "" || true; return; fi
  # The group ids whose name or description names a DRS replication/conversion server group.
  local sgs sg n
  sgs="$(jq -r '.[]?
    | select(((.[1] // "") + " " + (.[2] // "")) | test("(Replication|Conversion) Server Security Group"; "i"))
    | .[0]' <<<"$AOUT")"
  if [[ -z "$sgs" ]]; then skipped "e) no DRS replication/conversion security groups in $VPC"; return; fi
  while IFS= read -r sg; do
    [[ "$sg" =~ ^sg-[0-9a-f]+$ ]] || continue
    aws_try aws ec2 delete-security-group --group-id "$sg"
    n=0
    # #126: a server still in DRS keeps its replication interfaces, so there is nothing to wait for
    while ! $SERVER_LEFT && [[ $ARC -ne 0 ]] && grep -q 'DependencyViolation' <<<"$AERR" && (( n < ${LAB_DOWN_POLLS:-30} )); do
      n=$((n + 1)); sleep "${LAB_DOWN_SLEEP:-10}"
      aws_try aws ec2 delete-security-group --group-id "$sg"
    done
    if $SERVER_LEFT && [[ $ARC -ne 0 ]] && grep -q 'DependencyViolation' <<<"$AERR"; then
      echo "retry later: e) security group $sg is in use and a source server is still in DRS; not waiting for it"
      RETRY=true
    elif [[ $ARC -ne 0 ]] && grep -q 'DependencyViolation' <<<"$AERR"; then
      echo "retry later: e) security group $sg still has dependencies (replication ENIs draining);" \
        "rerun lab-down in a few minutes"
      RETRY=true
    else
      step_result "e) delete-security-group $sg" e "deleted security group $sg" || true
    fi
  done <<<"$sgs"
}
sg_cleanup

# b2) (#376) the instance DRS launched at a failback is not a recovery instance of the server any more: terminate it (its
#     subnet and security group could not be deleted otherwise), then wait until it is gone. Only an instance that
#     the host-name lookup matched is here, so it carries drs-fsxn:host=<host>. Its non-root volumes stay (DRS keeps
#     them on termination) and are removed by step i with --purge-orphan-volumes, or listed by step g.
for fb in "${FB_INSTS[@]+"${FB_INSTS[@]}"}"; do
  [[ -n "$fb" ]] || continue
  case "$(instance_state "$fb")" in
    terminated|not-found) skipped "b2) failback instance $fb is already gone"; continue ;;
  esac
  aws_try aws ec2 terminate-instances --instance-ids "$fb"
  if step_result "b2) terminate-instances $fb" b2 "terminated the failback instance $fb"; then
    for _ in $(seq 1 "${LAB_DOWN_JOB_POLLS:-240}"); do
      case "$(instance_state "$fb")" in terminated|not-found) break ;; esac
      sleep "${LAB_DOWN_SLEEP:-10}"
    done
  fi
done

# f) terraform destroy
# lab_volume_note: (#145) name the non-root volumes still in the lab file systems, so a rejected SVM delete
# ("non-root volumes") is explained in the log instead of looking like a hang.
lab_volume_note() {
  [[ -n "$FSX_IDS" ]] && $CAN_AWS || return 0
  if lab_volumes; then
    local list; list="$(awk -F'\t' '$5 != "true" && $1 != "" {
      printf "%s%s (%s%s)", s, $2, $1, ($4 != "" && $4 != "CREATED") ? ", " $4 : ""; s = ", " }' <<<"$LAB_VOLS")"
    echo "f) non-root volumes in the lab file systems: ${list:-none}"
  else
    skipped "f) could not list the lab volumes before terraform destroy ($AERR)"
  fi
}
NONROOT='non-root volumes'   # what FSx answers when the SVM delete finds a volume left (#145)
# #222 M5: an AWS Backup job still running on a lab volume can make destroy fail on that volume. #253: FSx backup
# jobs cannot be stopped, so wait for them, at most LAB_DOWN_BACKUP_POLLS x LAB_DOWN_SLEEP (default 180 x 10 s,
# 30 minutes; a lab volume's job took about 25), then go on and name any still running.
# backup_jobs: BJOBS = the running AWS Backup jobs on lab volumes ("<job id> (<volume id>)", comma separated)
backup_jobs() {
  aws_try aws backup list-backup-jobs --by-state RUNNING --output json
  [[ $ARC -eq 0 ]] || return 1
  BJOBS="$(jq -r --arg ids "$(paste -sd' ' - <<<"$FSX_IDS")" '($ids | split(" ")) as $fs
    | [.BackupJobs[]? | select(.ResourceArn as $r | any($fs[]; . as $f | $r | contains("/" + $f + "/")))
       | "\(.BackupJobId) (\(.ResourceArn | split("/") | last))"] | join(", ")' <<<"$AOUT" 2>/dev/null || true)"
}
if $CAN_AWS && [[ -n "$FSX_IDS" ]]; then
  if backup_jobs; then
    if [[ -n "$BJOBS" ]]; then
      echo "f) waiting for AWS Backup job(s) on lab volumes: $BJOBS (FSx backup jobs cannot be stopped;" \
        "at most ${LAB_DOWN_BACKUP_POLLS:-180} polls)"
      n=0
      while [[ -n "$BJOBS" ]] && (( n < ${LAB_DOWN_BACKUP_POLLS:-180} )); do
        n=$((n + 1)); sleep "${LAB_DOWN_SLEEP:-10}"
        backup_jobs || break
      done
      if [[ $ARC -ne 0 ]]; then
        skipped "f) could not list running AWS Backup jobs ($AERR); a running one can make terraform destroy fail"
      elif [[ -n "$BJOBS" ]]; then
        skipped "f) AWS Backup job(s) still running after the wait on lab volumes: $BJOBS; terraform destroy can" \
          "fail on those volumes until the jobs end (they cannot be stopped); rerun lab-down then"
      else
        ok "f) the AWS Backup jobs on lab volumes ended"
      fi
    fi
  else
    skipped "f) could not list running AWS Backup jobs ($AERR); a running one can make terraform destroy fail"
  fi
fi
err="$(mktemp)"; trc=0
STATE_LIST="$(terraform -chdir="$TF_DIR" state list 2>"$err")" || trc=$?
if [[ $trc -ne 0 ]] && ! grep -Eiq 'No state file' "$err"; then
  failed "terraform state list failed ($(tr '\n' ' ' <"$err")); not treating it as already destroyed" f
elif [[ $trc -eq 0 && -n "$STATE_LIST" && -n "$DRILL_BLOCK" ]]; then
  msg="f) terraform destroy not run: drill clone volumes $DRILL_BLOCK are still in the lab SVM (step a2);"
  failed "$msg rerun lab-down once they are gone" f
elif [[ $trc -eq 0 && -n "$STATE_LIST" ]]; then
  # #186: an air-gapped backup vault (opt-in backup_air_gapped) cannot be deleted while it holds recovery points
  # younger than its minimum retention, so destroy would fail on it. Leave it out of Terraform and name it.
  while IFS= read -r addr; do
    [[ "$addr" == *aws_backup_logically_air_gapped_vault* ]] || continue
    if terraform -chdir="$TF_DIR" state rm "$addr" >/dev/null 2>&1; then
      skipped "f) air-gapped backup vault $addr left in place: it keeps its recovery points (and bills) until" \
        "their minimum retention ends; delete it then with aws backup delete-backup-vault. Until then a lab-up" \
        "with backup_air_gapped and the same name_prefix fails (the vault name is taken): use another name_prefix"
    else
      failed "terraform state rm $addr failed; destroy may fail on the air-gapped vault" f
    fi
  done <<<"$STATE_LIST"
  lab_volume_note
  tlog="$(mktemp)"
  if terraform -chdir="$TF_DIR" destroy -auto-approve -input=false 2>&1 | tee "$tlog"; then
    ok "f) terraform destroy"
  elif $CAN_AWS && { [[ -n "$VPC" ]] || grep -q "$NONROOT" "$tlog"; }; then
    if grep -q "$NONROOT" "$tlog"; then
      # A drill clone left after a2 (a late teardown, FSx still listing it): wait for it, then retry once.
      echo "f) terraform destroy failed: the SVM still has non-root volumes; waiting for the drill clones," \
        "then retrying destroy once"
      drill_wait || true
      lab_volume_note
    fi
    if [[ -n "$VPC" ]]; then
      echo "f) terraform destroy failed; re-running step e (DRS security groups) and retrying destroy once"
      sg_cleanup
    fi
    if terraform -chdir="$TF_DIR" destroy -auto-approve -input=false; then
      ok "f) terraform destroy (after retry)"
    else
      failed "terraform destroy failed" f
    fi
  else
    failed "terraform destroy failed" f
  fi
else
  skipped "f) terraform state is empty: nothing to destroy"
fi
rm -f "$err" "${tlog:-}"

# drs_region_empty <label> <step-letter>: the guard of both purges (h and i). Returns 0 when the region has no DRS
# source servers and no recovery instances; otherwise reports a failed count (FAILED) or a refusal and returns 1.
drs_region_empty() {
  local nsrv nri rc1 rc2 e1 e2
  aws_try aws drs describe-source-servers --filters '{}' --query 'length(items)' --output text
  nsrv="$AOUT"; rc1=$ARC; e1="$AERR"
  aws_try aws drs describe-recovery-instances --query 'length(items)' --output text
  nri="$AOUT"; rc2=$ARC; e2="$AERR"
  if [[ $rc1 -ne 0 || $rc2 -ne 0 || ! "$nsrv" =~ ^[0-9]+$ || ! "$nri" =~ ^[0-9]+$ ]]; then
    failed "$1: could not count DRS source servers/recovery instances ($e1 $e2); deleted nothing" "$2"
    return 1
  fi
  if [[ "$nsrv" -ne 0 || "$nri" -ne 0 ]]; then
    echo "$1 refused: $REGION still has $nsrv DRS source server(s) and $nri recovery instance(s); deleted nothing"
    return 1
  fi
  return 0
}

# purge_orphans <step> <label> <noun> <id regex> <delete op> <id flag> <none-left message> <describe op and args...>:
# the orphan purges of steps h and i. Lists the ids (aws ec2 <describe...> --output text) and deletes each one that
# matches <id regex>, one aws ec2 <delete op> <id flag> <id> call per id.
purge_orphans() {
  local step="$1" label="$2" noun="$3" re="$4" op="$5" flag="$6" none="$7" id n=0
  shift 7
  aws_try aws ec2 "$@" --output text
  if [[ $ARC -ne 0 ]]; then step_result "$label: $1" "$step" "" || true; return 0; fi
  for id in ${AOUT//None/}; do
    [[ "$id" =~ $re ]] || continue
    n=$((n + 1))
    aws_try aws ec2 "$op" "$flag" "$id"
    step_result "$step) purge $op $id" "$step" "purged orphan $noun $id" || true
  done
  [[ $n -gt 0 ]] || skipped "$label: $none"
}

# h) DRS snapshots: exactly the ids collected for the lab source server, plus orphans only on request
if ! $CAN_AWS; then
  skipped "h) snapshots: no region"
  $PURGE && failed "h) --purge-orphan-snapshots needs a region (pass --region <region> or set AWS_REGION)" h
else
  if [[ ${#SNAPS[@]} -eq 0 ]]; then skipped "h) no DRS snapshots were collected for the lab source server"; fi
  for sn in "${SNAPS[@]+"${SNAPS[@]}"}"; do
    aws_try aws ec2 delete-snapshot --snapshot-id "$sn"
    step_result "h) delete-snapshot $sn" h "deleted snapshot $sn" || true
  done
  if $PURGE && drs_region_empty "h) purge" h; then
    purge_orphans h "h) purge" snapshot '^snap-[0-9a-f]+$' delete-snapshot --snapshot-id \
      "no DRS-tagged snapshots in $REGION" describe-snapshots --owner-ids self \
      --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" --query 'Snapshots[].SnapshotId'
  fi
fi

# h2) #112: what DRS tagged for this deployment (onboard.sh sets the staging tag). Unlike step h it needs no source
# server ID, so it also finds the leftovers of an interrupted teardown. A snapshot of a source server that still
# exists is kept, as is any volume in use.
if $CAN_AWS && [[ -n "${DEPLOY_PREFIX#/}" ]]; then
  TAG="Name=tag:drs-fsxn:deployment,Values=${DEPLOY_PREFIX#/}" n=0
  aws_try aws drs describe-source-servers --filters '{}' --query 'items[].sourceServerID' --output text
  if [[ $ARC -ne 0 ]]; then
    step_result "h2) source servers (no tagged snapshot deleted)" h2 "" || true
  else
    live=" ${AOUT//$'\t'/ } "
    aws_try aws ec2 describe-snapshots --owner-ids self --filters "$TAG" --output text --query \
      'Snapshots[].[SnapshotId, Tags[?Key==`AWSElasticDisasterRecovery-SourceServerID`]|[0].Value]'
    if [[ $ARC -ne 0 ]]; then
      step_result "h2) describe-snapshots" h2 "" || true
    else
      while read -r sn sid; do
        [[ "$sn" =~ ^snap-[0-9a-f]+$ && "$sid" =~ ^s-[0-9a-f]+$ && "$live" != *" $sid "* ]] || continue
        n=$((n + 1))
        aws_try aws ec2 delete-snapshot --snapshot-id "$sn"
        step_result "h2) delete-snapshot $sn" h2 "deleted tagged snapshot $sn" || true
      done <<<"${AOUT//None/}"
    fi
  fi
  aws_try aws ec2 describe-volumes --filters "$TAG" Name=status,Values=available \
    Name=tag-key,Values=AWSElasticDisasterRecoveryManaged --query 'Volumes[].VolumeId' --output text
  if [[ $ARC -ne 0 ]]; then
    step_result "h2) describe-volumes" h2 "" || true
  else
    for v in ${AOUT//None/}; do
      [[ "$v" =~ ^vol-[0-9a-f]+$ ]] || continue
      n=$((n + 1))
      aws_try aws ec2 delete-volume --volume-id "$v"
      step_result "h2) delete-volume $v" h2 "deleted tagged volume $v" || true
    done
  fi
  [[ $n -gt 0 ]] || skipped "h2) no DRS leftovers tagged for this deployment"
fi

# i) orphan DRS volumes, only on request and under the same guard as the snapshot purge
if $PURGE_VOL; then
  if ! $CAN_AWS; then
    failed "i) --purge-orphan-volumes needs a region (pass --region <region> or set AWS_REGION)" i
  elif drs_region_empty "i) volume purge" i; then
    purge_orphans i "i) volume purge" volume '^vol-[0-9a-f]+$' delete-volume --volume-id \
      "no unattached DRS-tagged volumes in $REGION" describe-volumes \
      --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" "Name=status,Values=available" \
      --query 'Volumes[].VolumeId' 
  fi
fi

# g) leftovers: list only
if $CAN_AWS; then
  echo "g) leftover DRS-managed EBS resources (NOT deleted; review, then delete them manually):"
  aws_try aws ec2 describe-volumes --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Volumes[].[VolumeId,Size,State]' --output text
  if [[ $ARC -ne 0 ]]; then
    failed "g) describe-volumes ($AERR)" g
  elif [[ -n "$AOUT" ]]; then
    sed 's/^/  volume   /;s/\t/  /g;s/$/ (id size-GiB state)/' <<<"$AOUT"
  else
    echo "  no volumes"
  fi
  aws_try aws ec2 describe-snapshots --owner-ids self \
    --filters "Name=tag-key,Values=AWSElasticDisasterRecoveryManaged" \
    --query 'Snapshots[].[SnapshotId,VolumeSize,State]' --output text
  if [[ $ARC -ne 0 ]]; then
    failed "g) describe-snapshots ($AERR)" g
  elif [[ -n "$AOUT" ]]; then
    sed 's/^/  snapshot /;s/\t/  /g;s/$/ (id size-GiB state)/' <<<"$AOUT"
  else
    echo "  no snapshots"
  fi
  echo "  note: this lists every DRS-tagged volume/snapshot in $REGION, not only the lab's; review before deleting."
  echo "        unattached volumes: DRS usually removes them itself after a delay;" \
    "or rerun with --purge-orphan-volumes (same guard as snapshots)."
  echo "        snapshots from earlier runs: rerun with --purge-orphan-snapshots" \
    "(only deletes when the region has no DRS source servers or recovery instances)."
else
  skipped "g) leftover listing: no region;" \
    "pass --region <region> (or set AWS_REGION) to run the AWS steps and the leftover listing"
fi

if [[ ${#FAILS[@]} -gt 0 ]]; then
  echo "lab-down: FAILED steps: ${FAILS[*]} (teardown is incomplete; fix the errors above and rerun)" >&2
  exit 1
fi
$RETRY && echo "lab-down: some items need a retry later; rerun this script"
if [[ -z "$SRC$VPC${ALL_SIDS[*]:-}" ]] && ! $RETRY; then echo "lab-down: everything was already gone"; fi
exit 0
