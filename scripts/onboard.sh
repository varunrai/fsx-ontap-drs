#!/usr/bin/env bash
# Onboard an existing EC2 Windows iSCSI server using only the module's outputs:
#   preflight (abort on any FAIL) -> DRS agent, boot disk only -> host record (register_source)
#   -> locked snapshot ladder (ensure_ladder, #180) and volume tags
#   -> launch settings, launch template and post-launch trigger -> optional first drill.
# Each step reads the current state first, so a rerun with the same inputs changes nothing.
# #NNN numbers are GitHub issues of this repo; G-04 and G-09 are requirements in docs/validation/evidence.md
# (G-04: DRS replicates the boot disk only, not the iSCSI disks; G-09: multi-volume crash consistency).
set -euo pipefail
usage() {
  cat <<USAGE
Usage: $0 --instance-id <i-...> --hostname <HOST> --iqn <iqn...> [options]
  --instance-id       EC2 instance id of the existing Windows server
  --hostname          Windows computer name (1-15 letters, digits, hyphens)
  --iqn               host iSCSI initiator IQN (must start with "iqn.")
  --cg                ONTAP consistency group (required when the LUNs span several volumes; not with the ladder, #196)
  --settings          extra host-record settings as a JSON object, e.g. '{"allowFenceStop":true}'
  --backend NAME      the file system's name in the orchestrator's backend registry (#125; also DRS_FSXN_BACKEND).
                      Needed when the deployment serves several file systems, unless --fsx-id names one: the
                      script reads <param-prefix>/backends (ssm:GetParameter) for its prefix and FSx id
  --fsx-id            FSx for ONTAP file system id         (default: the backend's, else Terraform fsx_file_system_id)
  --dr-subnet-id      DR subnet for staging and launch     (default: dr_subnet_id)
  --isolated-sg-id    isolated security group for launch   (default: isolated_security_group_id)
  --instance-profile  recovery instance profile name       (default: recovery_instance_profile)
  --post-launch-doc   post-launch SSM document name        (default: post_launch_document)
  --function-name     orchestrator Lambda function name    (default: orchestrator_function)
  --param-prefix      deployment SSM parameter prefix      (default: param_prefix)
  --region            AWS region                           (default: REGION, Terraform output, AWS_REGION)
  --boot-login        log in from a startup task instead of saved logins, so a DRS copy needs no reboot while
                      isolated (#153); sets bootLogin in the host record. Services that need the LUN drives must
                      start after the task (a dependency or a delayed start).
  --verify-reboot     with --boot-login: reboot the server once and check that its iSCSI disks come back
  --boot-login-doc    boot-login SSM document name         (default: source_boot_login_document)
  --ladder <spec>     locked snapshot ladder (#180) as schedule:count:retentionHours[,...]; schedules are ONTAP's
                      5min, 8hour, hourly, daily, weekly (default hourly:24:24,daily:7:168). Every retention must be
                      within the module's lock_max_hours; the lab uses 5min:12:1. Locked snapshots cannot be
                      deleted before they expire, and neither can their volume.
  --no-ladder         do not set up the ladder (the volumes are still tagged for AWS Backup); needed when the LUNs
                      span volumes or a consistency group: ONTAP cannot lock snapshots there (#196)
  --drill             start a first drill (scripts/drs-test.sh drill) after onboarding
Terraform outputs are read from TF_DIR (default examples/lab; existing servers: TF_DIR=examples/existing).
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
[[ $# -gt 0 ]] || { usage >&2; exit 2; }

INSTANCE="" HOST="" IQN="" CG="" SETTINGS="{}" FSX_ID="" DRILL=false BOOT_LOGIN=false VERIFY_REBOOT=false
LADDER="hourly:24:24,daily:7:168" USE_LADDER=true
O_SUBNET="" O_SG="" O_PROF="" O_DOC="" O_FN="" O_PREFIX="" O_BL_DOC="" O_BACKEND=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --drill) DRILL=true; shift; continue ;;
    --boot-login) BOOT_LOGIN=true; shift; continue ;;
    --verify-reboot) VERIFY_REBOOT=true; shift; continue ;;
    --no-ladder) USE_LADDER=false; shift; continue ;;
    --instance-id|--hostname|--iqn|--cg|--settings|--fsx-id|--dr-subnet-id|--isolated-sg-id|--instance-profile|\
    --post-launch-doc|--function-name|--param-prefix|--region|--boot-login-doc|--ladder|--backend)
      [[ $# -ge 2 && -n "$2" ]] || bad "$1 needs a value" ;;
    *) bad "unknown argument '$1'" ;;
  esac
  case "$1" in
    --instance-id) INSTANCE="$2" ;; --hostname) HOST="$2" ;; --iqn) IQN="$2" ;; --cg) CG="$2" ;;
    --settings) SETTINGS="$2" ;; --fsx-id) FSX_ID="$2" ;; --dr-subnet-id) O_SUBNET="$2" ;;
    --isolated-sg-id) O_SG="$2" ;; --instance-profile) O_PROF="$2" ;; --post-launch-doc) O_DOC="$2" ;;
    --function-name) O_FN="$2" ;; --param-prefix) O_PREFIX="$2" ;; --region) REGION="$2" ;;
    --boot-login-doc) O_BL_DOC="$2" ;; --ladder) LADDER="$2" ;; --backend) O_BACKEND="$2" ;;
  esac
  shift 2
done

# Validate before any AWS call. Values only ever reach aws/jq as separate arguments (argv, jq --arg).
[[ -n "$INSTANCE" && -n "$HOST" && -n "$IQN" ]] || bad "--instance-id, --hostname and --iqn are required"
[[ "$INSTANCE" =~ ^i-[0-9a-f]{8,17}$ ]] || bad "invalid instance id '$INSTANCE'"
[[ "$HOST" =~ ^[A-Za-z0-9-]{1,15}$ ]] || bad "invalid hostname '$HOST' (1-15 letters, digits, hyphens)"
[[ "$IQN" == iqn.* && "$IQN" =~ ^[A-Za-z0-9.:_-]+$ ]] || bad "invalid IQN '$IQN' (must start with iqn.)"
[[ -z "$CG" || "$CG" =~ ^[A-Za-z0-9_]+$ ]] || bad "invalid consistency group '$CG' (letters, digits, underscore)"
jq -e 'type == "object"' <<<"$SETTINGS" >/dev/null 2>&1 || bad "--settings must be a JSON object"
[[ "$VERIFY_REBOOT" == false || "$BOOT_LOGIN" == true ]] || bad "--verify-reboot needs --boot-login"
[[ "$LADDER" =~ ^[a-z0-9]+:[0-9]+:[0-9]+(,[a-z0-9]+:[0-9]+:[0-9]+)*$ ]] \
  || bad "invalid --ladder '$LADDER' (schedule:count:retentionHours[,...], e.g. hourly:24:24)"
LADDER_JSON="$(jq -cn --arg l "$LADDER" '$l | split(",") | map(split(":") | {schedule: .[0], count: (.[1] | tonumber),
  retentionHours: (.[2] | tonumber)})')"
[[ -n "$O_FN" ]] && export DRS_FSXN_FN="$O_FN"
[[ -n "$O_PREFIX" ]] && export DRS_FSXN_PREFIX="$O_PREFIX"
. "$(dirname "$0")/names.sh"
[[ -z "$O_BACKEND" ]] || valid_backend_name "$O_BACKEND" \
  || bad "invalid --backend '$O_BACKEND' (a registry name: ^[a-z0-9][a-z0-9_-]{0,31}\$)"
[[ -n "$O_BACKEND" ]] && export DRS_FSXN_BACKEND="$O_BACKEND"

. "$(dirname "$0")/common.sh"
require_region
# #125: the file system to onboard on (its registry name, host-record prefix and FSx id). Before the Terraform
# default for FSX_ID: only an --fsx-id the operator gave may choose the file system.
resolve_backend
DR_SUBNET_ID="${O_SUBNET:-$(tf_out_opt dr_subnet_id)}"
ISOLATED_SG_ID="${O_SG:-$(tf_out_opt isolated_security_group_id)}"
RECOVERY_INSTANCE_PROFILE="${O_PROF:-$(tf_out_opt recovery_instance_profile)}"
POST_LAUNCH_DOC="${O_DOC:-$(tf_out_opt post_launch_document)}"
[[ -n "$BACKEND" ]] || FSX_ID="${FSX_ID:-$(tf_out_opt fsx_file_system_id)}"   # the single form
BOOT_LOGIN_DOC=""
$BOOT_LOGIN && BOOT_LOGIN_DOC="${O_BL_DOC:-$(tf_out_opt source_boot_login_document)}"
required=(FN PREFIX DR_SUBNET_ID ISOLATED_SG_ID RECOVERY_INSTANCE_PROFILE POST_LAUNCH_DOC FSX_ID)
$BOOT_LOGIN && required+=(BOOT_LOGIN_DOC)
missing=""
for v in "${required[@]}"; do
  [[ -n "${!v}" ]] || missing+=" $v"
done
[[ -z "$missing" ]] || die "unresolved:$missing (pass the matching option or set TF_DIR to a deployed example)"
# Child scripts read the same values (env beats their Terraform defaults); they resolve the same backend again.
export REGION DRS_FSXN_FN="$FN" DRS_FSXN_PREFIX="$DEPLOY_PREFIX" DRS_FSXN_BACKEND="$BACKEND" DRS_FSXN_HOST="$HOST" \
  DRS_FSXN_SRC="$INSTANCE" \
  DR_SUBNET_ID ISOLATED_SG_ID RECOVERY_INSTANCE_PROFILE POST_LAUNCH_DOC
HOST_KEY="$(host_key "$HOST")"   # the Lambda stores records under the upper-case short name

# Progress record <prefix>/onboarding/<HOST> for the status page's readiness view. Best effort: a failed write
# is logged and never changes what this script does or its exit code.
PROGRESS_STARTED="$(date -u +%Y-%m-%dT%H:%M:%SZ)" CUR_STEP=1 CUR_NAME=preflight
LAST_ERR="" PREFLIGHT_AT="" PROGRESS_DONE=false
PREFLIGHT_JSON_OUT="$(mktemp)"; export PREFLIGHT_JSON_OUT
LAST_ERR_FILE="$(mktemp)"   # die also writes here: a die inside $( ... ) cannot set LAST_ERR in this shell (#222)
# progress <running|done|failed>: write the record for the current step (CUR_STEP, CUR_NAME).
progress() {
  local now pf json
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  # The preflight result (preflight.sh writes it to PREFLIGHT_JSON_OUT), or null before preflight has run.
  pf="$(jq -c --arg at "$PREFLIGHT_AT" 'select(type == "object") | {at: $at, result, checks}' "$PREFLIGHT_JSON_OUT" \
    2>/dev/null || true)"
  [[ -n "$pf" ]] || pf=null
  json="$(jq -cn --arg host "$HOST_KEY" --arg iid "$INSTANCE" --arg st "$1" \
    --argjson step "$CUR_STEP" --arg name "$CUR_NAME" \
    --arg started "$PROGRESS_STARTED" --arg now "$now" --arg err "${LAST_ERR:0:300}" --argjson pf "$pf" \
    '{v: 1, host: $host, instanceId: $iid, status: $st, step: $step, stepName: $name, startedAt: $started,
      updatedAt: $now, error: (if $err == "" then null else $err end), preflight: $pf}')"
  # SSM standard parameters hold 4 KB: drop the per-check detail rather than lose the record.
  (( $(printf '%s' "$json" | wc -c) < 4000 )) || json="$(jq -c '.preflight.checks = []' <<<"$json")"
  aws ssm put-parameter --name "$PREFIX/onboarding/$HOST_KEY" --type String --overwrite --value "$json" \
    >/dev/null 2>&1 || log "progress record not written (continuing)"
}
step() { CUR_STEP="$1" CUR_NAME="$2"; progress running; }   # step <number> <name>
# common.sh's die, also kept for the progress record (in the file too, for a die in a subshell)
die() { LAST_ERR="$*"; printf '%s' "$*" >"$LAST_ERR_FILE" 2>/dev/null || true; log "ERROR: $*"; exit 1; }
# on_exit: a failed run (any non-zero exit) marks the record failed, with the error or the step it stopped in.
on_exit() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 )) && ! $PROGRESS_DONE; then
    [[ -n "$LAST_ERR" ]] || LAST_ERR="$(cat "$LAST_ERR_FILE" 2>/dev/null || true)"
    [[ -n "$LAST_ERR" ]] || LAST_ERR="exit $rc during $CUR_NAME"
    progress failed
  fi
  rm -f "$PREFLIGHT_JSON_OUT" "$LAST_ERR_FILE"
  exit "$rc"
}
trap on_exit EXIT

# stored_host_record: the host record stored in SSM (<prefix>/host/<key>) as a JSON object; {} when there is none.
stored_host_record() {
  local r
  r="$(aws ssm get-parameter --name "$PREFIX/host/$HOST_KEY" --query Parameter.Value --output text 2>/dev/null \
    || true)"
  jq -e 'type == "object"' <<<"$r" >/dev/null 2>&1 || r='{}'
  printf '%s\n' "$r"
}

step 1 preflight; log "1/4 preflight $INSTANCE ($HOST)"
pf=("$INSTANCE" --fsx-id "$FSX_ID" --iqn "$IQN" --region "$REGION")
[[ -n "$CG" ]] && pf+=(--cg "$CG")
pf_rc=0; bash "$SCRIPT_DIR/preflight.sh" "${pf[@]}" || pf_rc=$?
PREFLIGHT_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
(( pf_rc == 0 )) || die "preflight reported a FAIL (see above); nothing was changed"
# #196: ONTAP cannot lock snapshots on a volume in a consistency group, so the ladder needs all of the host's LUNs
# in one volume and no --cg; a multi-volume host needs a consistency group (G-09) and snapshotSelection=latest.
# Checked before anything changes; the volumes are also the AWS Backup tag targets.
FACTS="$(invoke_lambda "$(with_backend "$(jq -cn --arg i "$IQN" '{action: "preflight_facts", iqn: $i}')")")" \
  || die "could not read the host's volumes from ONTAP (Lambda preflight_facts); nothing was changed"
HOST_VOLS="$(jq -c '.volumes' <<<"$FACTS" 2>/dev/null || echo null)"
jq -e 'type == "array" and length > 0' <<<"$HOST_VOLS" >/dev/null \
  || die "could not read the host's volumes from ONTAP (preflight_facts);" \
    "they decide the locked snapshot ladder (#196) and the AWS Backup tags; nothing was changed"
# #252: a full onboarding describes the host as it is now. A stored consistencyGroup that ONTAP no longer has the
# host's volumes in, with none given (--cg or --settings), is stale: a drill would look for the group and fail closed.
# It is dropped from the host record. An unreadable group list (preflight_facts errors) drops nothing.
DROP='[]'
stale_cg="$(jq -r '.consistencyGroup // ""' <<<"$(stored_host_record)")"
if [[ -n "$stale_cg" && -z "$CG" ]] && ! jq -e 'has("consistencyGroup")' <<<"$SETTINGS" >/dev/null \
    && [[ -z "$(jq -r '.consistencyGroup // ""' <<<"$FACTS")" ]] \
    && ! jq -e '(.errors // []) | any(startswith("consistencyGroup"))' <<<"$FACTS" >/dev/null; then
  DROP='["consistencyGroup"]'
  log "host record: dropping consistencyGroup $stale_cg (the host's volumes are in no consistency group; no --cg given)"
fi
if (( $(jq length <<<"$HOST_VOLS") > 1 )); then
  # The LUNs span several volumes: no ladder (--no-ladder), and the host record (stored record + --settings + --cg,
  # without what #252 drops) needs a consistency group (or allowInconsistentSnapshots) and snapshotSelection=latest.
  span="$(jq -r 'join(", ")' <<<"$HOST_VOLS")" found_cg="$(jq -r '.consistencyGroup // ""' <<<"$FACTS")"
  stored="$(stored_host_record)"
  merged="$(jq -c --argjson s "$SETTINGS" --arg cg "$CG" --argjson d "$DROP" \
    '(. + $s + (if $cg == "" then {} else {consistencyGroup: $cg} end)) | delpaths([$d[] | [.]])' <<<"$stored")"
  remedy="re-run with --no-ladder --cg ${CG:-${found_cg:-<consistency group>}}"
  remedy+=" --settings '{\"snapshotSelection\":\"latest\"}', or move the LUNs into one volume"
  if $USE_LADDER; then
    die "the LUNs span volumes $span: locked restore points need them in one volume" \
      "(ONTAP cannot lock snapshots on volumes in a consistency group, #196); $remedy; nothing was changed"
  fi
  jq -e '(.consistencyGroup // "") != "" or .allowInconsistentSnapshots == true' <<<"$merged" >/dev/null \
    || die "the LUNs span volumes $span: drills need a consistency group for consistent snapshots (G-09);" \
      "$remedy; nothing was changed"
  jq -e '.snapshotSelection == "latest"' <<<"$merged" >/dev/null \
    || die "the LUNs span volumes $span: such a host has no locked restore points (#196)" \
      "and needs snapshotSelection=latest; $remedy; nothing was changed"
elif $USE_LADDER && [[ -n "$CG" ]]; then
  die "--cg $CG: ONTAP cannot lock snapshots on volumes in a consistency group (#196);" \
    "drop --cg for a one-volume host, or re-run with --no-ladder; nothing was changed"
elif $USE_LADDER && [[ -n "$(jq -r '.consistencyGroup // ""' <<<"$FACTS")" ]]; then
  # #222: preflight found the volume in a group without --cg; ensure_ladder would refuse only after steps 2 and 3.
  die "volume $(jq -r '.[0]' <<<"$HOST_VOLS") is in consistency group $(jq -r '.consistencyGroup' <<<"$FACTS"):" \
    "ONTAP cannot lock snapshots on volumes in a consistency group (#196); remove the volume from the group," \
    "or re-run with --no-ladder; nothing was changed"
fi
# #222: the AWS Backup tag (step 3) goes on the host's volumes on the Lambda's own SVM, never on a volume of the
# same name in another SVM of the file system. A Lambda older than this answer has no .svm: then the file system
# must have one SVM only.
FACTS_SVM="$(jq -r '.svm // ""' <<<"$FACTS")"
SVMS="$(aws fsx describe-storage-virtual-machines --filters "Name=file-system-id,Values=$FSX_ID" --output json)" \
  || die "could not list the SVMs of $FSX_ID (they decide which volumes get the AWS Backup tag); nothing was changed"
SVM_ID="$(jq -r --arg n "$FACTS_SVM" '[.StorageVirtualMachines[]? | select($n == "" or .Name == $n)]
  | if length == 1 then .[0].StorageVirtualMachineId else empty end' <<<"$SVMS")"
[[ -n "$SVM_ID" ]] || die "could not tell the orchestrator's SVM (${FACTS_SVM:-not reported by an older Lambda}) on" \
  "file system $FSX_ID; it decides which volumes get the AWS Backup tag; nothing was changed"

step 2 agent; log "2/4 DRS agent (boot disk only)"
# Match on the EC2 instance id (unique). A live server with the same short hostname but another
# instance id would share the host record key and the hostname lookups of the other scripts: abort.
# SERVERS: every live source server with this instance id or this short hostname, with its replicated disk count.
SERVERS="$(aws drs describe-source-servers --filters '{}' --output json \
  | jq -c --arg h "${HOST,,}" --arg i "$INSTANCE" '
  [.items[] | select(.dataReplicationInfo.dataReplicationState != "DISCONNECTED")
    | ((.dataReplicationInfo.replicatedDisks // []) | length) as $r
    | {sid: .sourceServerID, iid: (.sourceProperties.identificationHints.awsInstanceID // ""),
       host: ((.sourceProperties.identificationHints.hostname // "") | ascii_downcase | split(".")[0]),
       state: .dataReplicationInfo.dataReplicationState,
       disks: (if $r > 0 then $r else ((.sourceProperties.disks // []) | length) end)}
    | select(.iid == $i or .host == $h)]')"
NOHINT="$(jq -r '[.[] | select(.iid == "")] | .[0].sid // empty' <<<"$SERVERS")"
[[ -z "$NOHINT" ]] || die "DRS source server $NOHINT matches hostname $HOST but has no awsInstanceID hint," \
  "so it cannot be tied to $INSTANCE (it is not an EC2-identified source server," \
  "for example a manually installed or non-EC2 agent). Disconnect or delete it," \
  "or reinstall the agent on $INSTANCE, then rerun."
OTHER="$(jq -r --arg i "$INSTANCE" '[.[] | select(.iid != $i)] | .[0] // empty | "\(.sid) (instance \(.iid))"' \
  <<<"$SERVERS")"
[[ -z "$OTHER" ]] || die "hostname $HOST is ambiguous: DRS source server $OTHER already uses it, not $INSTANCE." \
  "Rename the host or disconnect the other source server first."
SERVER="$(jq -c '.[0] // empty' <<<"$SERVERS")"
if [[ -n "$SERVER" ]]; then
  read -r SID STATE DISKS < <(jq -r '[.sid, .state, .disks] | @tsv' <<<"$SERVER")
  (( DISKS <= 1 )) \
    || die "source server $SID replicates $DISKS disks; expected the boot disk only (G-04). Reinstall the agent."
  log "agent already installed: $SID $STATE, $DISKS replicated disk(s); skipping install"
  # The install path applies these; enforce them here too (e.g. a first run that timed out before registration).
  ensure_replication_settings "$SID" "$DR_SUBNET_ID"
else
  bash "$SCRIPT_DIR/install-drs-agent.sh" "$INSTANCE" "$HOST"
  SID="$(source_server_by_instance "$INSTANCE")"
  [[ -n "$SID" ]] || die "no DRS source server with awsInstanceID $INSTANCE after the install" \
    "(a server registered without that hint cannot be matched; check describe-source-servers)"
fi
export DRS_FSXN_SID="$SID"

step 3 record; log "3/4 fencing tag and host record $PREFIX/host/$HOST_KEY"
# The fencing stop (ec2:StopInstances) is allowed only on instances carrying drs-fsxn:host (any value).
cur_tag="$(aws ec2 describe-tags --filters "Name=resource-id,Values=$INSTANCE" "Name=key,Values=drs-fsxn:host" \
  --query 'Tags[0].Value' --output text)"
[[ "$cur_tag" == "None" ]] && cur_tag=""
if [[ "$cur_tag" == "$HOST_KEY" ]]; then
  log "tag drs-fsxn:host=$HOST_KEY already set on $INSTANCE; skipping"
else
  log "tagging $INSTANCE drs-fsxn:host=$HOST_KEY${cur_tag:+ (was $cur_tag)}"
  aws ec2 create-tags --resources "$INSTANCE" --tags "Key=drs-fsxn:host,Value=$HOST_KEY"
fi
# #317: the deployment's DiskReport association targets drs-fsxn:deployment=<name_prefix> (the orchestrator Lambda is
# <name_prefix>-orchestrator), so another deployment's association never runs here.
DEPLOYMENT="${FN%-orchestrator}"
cur_dep="$(aws ec2 describe-tags --filters "Name=resource-id,Values=$INSTANCE" "Name=key,Values=drs-fsxn:deployment" \
  --query 'Tags[0].Value' --output text)"
[[ "$cur_dep" == "None" ]] && cur_dep=""
if [[ "$cur_dep" != "$DEPLOYMENT" ]]; then
  log "tagging $INSTANCE drs-fsxn:deployment=$DEPLOYMENT${cur_dep:+ (was $cur_dep)}"
  aws ec2 create-tags --resources "$INSTANCE" --tags "Key=drs-fsxn:deployment,Value=$DEPLOYMENT"
fi
if $BOOT_LOGIN; then
  # #153: the startup task logs in (without persistence, only on this instance ID) and the saved logins go, so a
  # DRS copy boots with no iSCSI login and needs no reboot while isolated. The live sessions stay up.
  log "boot login: converting $INSTANCE ($BOOT_LOGIN_DOC)"
  # #320: no summary line must reach the die below with its reason, not stop errexit on grep's status first
  bl="$(run_doc "$INSTANCE" "$BOOT_LOGIN_DOC" '{}' | tr -d '\r' | grep '^{' | tail -1 || true)"
  jq -e --arg i "$INSTANCE" \
    '.instanceId == $i and .persistentLeft == 0 and .taskRegistered == true and .connections > 0' \
    <<<"$bl" >/dev/null 2>&1 || die "boot login conversion did not verify: ${bl:-no summary}"
  log "boot login: task registered, $(jq -r '.removedPersistent' <<<"$bl") saved login(s) removed," \
    "$(jq -r '.connections' <<<"$bl") live connection(s)"
  if $VERIFY_REBOOT; then
    # iscsi_disks_online: how many iSCSI disks Windows has online
    iscsi_disks_online() {
      run_ps "$INSTANCE" "@(Get-Disk | ? BusType -eq 'iSCSI' | ? OperationalStatus -eq 'Online').Count" | tr -d '\r\n '
    }
    before="$(iscsi_disks_online)"
    log "boot login: rebooting $INSTANCE to check the startup task ($before iSCSI disk(s) online before)"
    reboot_and_wait "$INSTANCE"
    after=0
    for i in $(seq 1 12); do
      after="$(iscsi_disks_online)"
      [[ "$after" == "$before" ]] && break
      sleep 10
    done
    [[ "$after" == "$before" ]] || die "boot login: $after of $before iSCSI disk(s) online after the reboot"
    left="$(run_ps "$INSTANCE" "((iscsicli ListPersistentTargets | Select-String 'Total of') -join '')" | tr -d '\r')"
    log "boot login: $after iSCSI disk(s) back after the reboot; $left"
  fi
  SETTINGS="$(jq -c '. + {bootLogin: true}' <<<"$SETTINGS")"
fi
settings="$(jq -c --arg cg "$CG" '. + (if $cg == "" then {} else {consistencyGroup: $cg} end)' <<<"$SETTINGS")"
rec="$(stored_host_record)"
# Same merge as register_source: stored record + settings + identity fields, minus what #252 drops.
want="$(jq -cn --argjson r "$rec" --argjson s "$settings" --arg h "$HOST_KEY" --arg q "$IQN" --arg i "$INSTANCE" \
  --argjson d "$DROP" '($r + $s + {hostname: $h, iqn: $q, instanceId: $i}) | delpaths([$d[] | [.]])')"
if jq -en --argjson a "$rec" --argjson b "$want" '$a == $b' >/dev/null; then
  log "host record unchanged; skipping register_source"
else
  invoke_lambda "$(with_backend "$(jq -cn --arg h "$HOST" --arg i "$INSTANCE" --arg q "$IQN" --argjson s "$settings" \
    --argjson d "$DROP" '{action: "register_source", hostname: $h, instanceId: $i, iqn: $q}
     + (if $s == {} then {} else {settings: $s} end) + (if $d == [] then {} else {drop: $d} end)')")" | jq .
fi

if $USE_LADDER; then
  # #180: locked restore points. The Lambda adds or lengthens the drsfsxn_ladder policy (never shortens it), turns
  # snapshot locking on and takes a first locked snapshot; every lock stays within lock_max_hours.
  # The ladder is the second part of step 3 (same step number, its own step name in the progress record).
  step 3 ladder; log "3/4 locked snapshot ladder $LADDER"
  ladder="$(invoke_lambda "$(jq -cn --arg h "$HOST" --argjson s "$LADDER_JSON" \
    '{action: "ensure_ladder", hostname: $h, schedules: $s}')")"
  jq -r '"ladder: policy \(.policy) on \(.target) for \(.volumes | join(", "))"
    + (if .firstSnapshot then ", first locked snapshot \(.firstSnapshot)" else "" end)' <<<"$ladder" >&2
  HOST_VOLS="$(jq -c '.volumes' <<<"$ladder")"
fi
# Tag the host's FSx volumes for the AWS Backup selection (modules/backup), with or without the ladder: for a
# multi-volume host (no locked snapshots, #196) the AWS Backup copy is the only independent one.
# arns: the host's volumes that do not carry the tag yet.
arns="$(aws fsx describe-volumes --filters "Name=file-system-id,Values=$FSX_ID" --output json \
  | jq -r --argjson v "$HOST_VOLS" --arg svm "$SVM_ID" '
  .Volumes[] | select(.OntapConfiguration.StorageVirtualMachineId == $svm) | select(.Name as $n | $v | index($n))
  | select(any(.Tags[]?; .Key == "drs-fsxn:protect" and .Value == "true") | not)
  | .ResourceARN')"
for arn in $arns; do
  aws fsx tag-resource --resource-arn "$arn" --tags Key=drs-fsxn:protect,Value=true
  log "tagged ${arn##*/} drs-fsxn:protect=true"
done

step 4 launch; log "4/4 launch settings, launch template and post-launch trigger"
bash "$SCRIPT_DIR/configure-drs.sh"

# The DiskReport association runs every 30 minutes; run it once now so the disks parameter (drive letters,
# status page) exists straight away. Best effort: a failure here never fails the onboarding.
DR_ASSOC="$(aws ssm list-associations --query "Associations[?Name=='${DEPLOY_PREFIX#/}-DiskReport'].AssociationId | [0]" \
  --output text 2>/dev/null || true)"
if [[ -n "$DR_ASSOC" && "$DR_ASSOC" != "None" ]]; then
  aws ssm start-associations-once --association-ids "$DR_ASSOC" >/dev/null 2>&1 \
    && log "disk report association started; the disks parameter appears within a few minutes" \
    || log "could not start the disk report association (it runs on its own within 30 minutes)"
else
  log "no disk report association found (it runs every 30 minutes once the module is deployed)"
fi

progress done; PROGRESS_DONE=true
if [[ "$DRILL" == true ]]; then
  log "first drill"
  bash "$SCRIPT_DIR/drs-test.sh" drill
fi
log "onboarded $HOST ($INSTANCE)"
