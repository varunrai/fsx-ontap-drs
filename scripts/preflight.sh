#!/usr/bin/env bash
# Preflight for an existing Windows iSCSI server before onboarding.
# Gathers facts (AWS CLI, SSM, optional Lambda preflight_facts) and hands them to onboarding.preflight.
usage() {
  cat <<USAGE
Usage: $0 <instance-id> --fsx-id <fs-...> [--cg <name>] [--svm <name>] [--iqn <iqn>] [--region <r>] [--backend <name>]
  <instance-id>   EC2 instance id of the existing server
  --fsx-id        FSx for ONTAP file system id (required)
  --cg            consistency group name; checked in ONTAP to exist and contain every host volume
                  (otherwise discovered from ONTAP when available)
  --svm           SVM name; scopes the igroup, lun-map, consistency-group and LIF queries (default: with a backend,
                  that backend's SVM; without one, the Terraform output svm_name when available, else the
                  orchestrator's configured SVM). With several backends the Lambda refuses an SVM not the backend's
  --iqn           host IQN (otherwise read from the instance over SSM); with SSM, checked against the host's own
  --region        AWS region (otherwise REGION/AWS_REGION or Terraform outputs)
  --backend       the file system's name in the orchestrator's backend registry (#125; also DRS_FSXN_BACKEND);
                  otherwise the registry entry whose FSx id is --fsx-id
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
[[ $# -ge 1 && "$1" != -* ]] || { usage >&2; exit 2; }
INSTANCE="$1"; shift
[[ "$INSTANCE" =~ ^i-[0-9a-f]{8,17}$ ]] || { echo "invalid instance id '$INSTANCE'" >&2; usage >&2; exit 2; }
FSX_ID="" CG="" IQN="" SVM=""
. "$(dirname "$0")/names.sh"   # valid_backend_name, for the argument checks
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    # #216: check the value first; a `shift 2` with one argument left would fail and loop forever.
    --fsx-id|--cg|--svm|--iqn|--region|--backend) [[ $# -ge 2 && -n "$2" ]] || bad "$1 needs a value" ;;
    *) usage >&2; exit 2 ;;
  esac
  case "$1" in
    --fsx-id) FSX_ID="$2" ;; --cg) CG="$2" ;; --svm) SVM="$2" ;; --iqn) IQN="$2" ;; --region) REGION="$2" ;;
    --backend) valid_backend_name "$2" || bad "invalid --backend '$2' (a registry name)"
               export DRS_FSXN_BACKEND="$2" ;;
  esac
  shift 2
done
[[ -n "$FSX_ID" ]] || { usage >&2; exit 2; }

. "$(dirname "$0")/common.sh"
# #242: the Terraform svm_name is the primary file system's SVM; it is only a default when no backend is chosen
# (resolve_backend below), or a backend on another SVM would be read from the primary's SVM.
SVM_TF="$(tf_out_opt svm_name)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
require_region
export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"

log "FSx deployment type"
DEPLOY="$(aws fsx describe-file-systems --file-system-ids "$FSX_ID" \
  --query 'FileSystems[0].OntapConfiguration.DeploymentType' --output text 2>/dev/null || true)"
[[ "$DEPLOY" == "None" ]] && DEPLOY=""

SSM_ONLINE=false
[[ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$INSTANCE" \
  --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null || true)" == "Online" ]] && SSM_ONLINE=true

MPIO=null HOSTNAME_HINT="" SESS=null IQN_ACTUAL=""
if [[ "$SSM_ONLINE" == true ]]; then
  log "guest facts over SSM"
  # #328: one SSM command for all four facts (each read on its own; one that fails is left out, so unknown).
  # mpio: none / installed / claimed. iqn: #279, always read, also with --iqn: a typed IQN of another server must
  # fail the preflight. sessions: connections per target address (the design expects 2 to each LIF).
  guest="$(run_ps "$INSTANCE" '# preflight guest facts
$o = [ordered]@{}
try {
  if (-not (Get-WindowsFeature Multipath-IO).Installed -or -not (Get-Command Get-MSDSMSupportedHW -ErrorAction SilentlyContinue)) { $o.mpio = "none" }
  elseif (Get-MSDSMSupportedHW | ? { $_.VendorId -eq "MSFT2005" -and $_.ProductId -eq "iSCSIBusType_0x9" }) { $o.mpio = "claimed" }
  else { $o.mpio = "installed" }
} catch { }
try { $o.iqn = [string](Get-InitiatorPort | ? ConnectionType -eq "iSCSI").NodeAddress } catch { }
$o.hostname = $env:COMPUTERNAME
try { $o.sessions = @(Get-IscsiConnection -ErrorAction Stop | Group-Object TargetAddress | ForEach-Object { $_.Count }) -join "," } catch { }
$o | ConvertTo-Json -Compress' | tr -d '\r\n' || true)"
  jq -e 'type == "object"' <<<"$guest" >/dev/null 2>&1 || guest='{}'
  state="$(jq -r '.mpio // ""' <<<"$guest")"
  [[ "$state" == "claimed" ]] && MPIO=true || { [[ -n "$state" ]] && MPIO=false; }
  IQN_ACTUAL="$(jq -r '.iqn // ""' <<<"$guest" | tr -d ' ')"
  [[ -n "$IQN" ]] || IQN="$IQN_ACTUAL"
  HOSTNAME_HINT="$(jq -r '.hostname // ""' <<<"$guest" | tr -d ' ')"
  if jq -e 'has("sessions")' <<<"$guest" >/dev/null; then
    sess="$(jq -r '.sessions' <<<"$guest" | tr -d ' ')"
    if [[ "$sess" =~ ^[0-9]+(,[0-9]+)*$ ]]; then SESS="[$sess]"; elif [[ -z "$sess" ]]; then SESS="[]"; fi
  fi
fi

DRS=""
[[ -n "$HOSTNAME_HINT" ]] && SID="$(source_server_id "$HOSTNAME_HINT" "$INSTANCE" 2>/dev/null || true)" || SID=""
[[ -n "${SID:-}" ]] && DRS="$(aws drs describe-source-servers --filters "{\"sourceServerIDs\":[\"$SID\"]}" \
  --query 'items[0].dataReplicationInfo.dataReplicationState' --output text 2>/dev/null || true)"
[[ "$DRS" == "None" ]] && DRS=""

# ONTAP-side facts: one read-only Lambda call (preflight_facts: GET requests only; needs the orchestrator
# deployed, otherwise left unknown -> warn). The Lambda reads igroups by initiator, lun-maps by igroup,
# consistency groups and iSCSI LIFs and shapes them; a category it could not read comes back unknown and is
# named in "errors" (logged on one line to stderr). A failed call leaves every ONTAP fact unknown.
LUNS=null VOLS=null CGN="${CG:-}" CGERR="" LIFS=null
if [[ -n "${FN:-}" && -n "$IQN" ]]; then
  log "ONTAP facts via Lambda preflight_facts"
  resolve_backend   # #125: the file system's registry name (dies when several and none is named)
  [[ -n "$SVM" || -n "$BACKEND" ]] || SVM="$SVM_TF"
  err="$(mktemp)"; rc=0
  resp="$(invoke_lambda "$(with_backend "$(jq -cn --arg i "$IQN" --arg c "$CG" --arg s "$SVM" \
    '{action:"preflight_facts", iqn:$i} + (if $c == "" then {} else {consistencyGroup:$c} end)
     + (if $s == "" then {} else {svm:$s} end)')")" 2>"$err")" || rc=$?
  # A failed call, or an answer that is an error or has no LUN list, leaves every ONTAP fact unknown.
  if [[ $rc -ne 0 ]] \
    || ! jq -e 'type == "object" and (has("error") | not) and (has("errorMessage") | not) and has("luns")' \
      <<<"$resp" >/dev/null 2>&1; then
    log "preflight: ONTAP preflight_facts failed: $(head -c 200 "$err" | tr '\r\n' '  ' | sed 's/  */ /g')" \
      "(facts left unknown)"
    resp=""
  fi
  rm -f "$err"
  if [[ -n "$resp" ]]; then
    while IFS= read -r e; do
      log "preflight: ONTAP facts: could not read $e (fact left unknown)"
    done < <(jq -r '(.errors // [])[] | tostring | .[0:120]' <<<"$resp")
    LUNS="$(jq -c '.luns' <<<"$resp")"; VOLS="$(jq -c '.volumes' <<<"$resp")"
    CGN="$(jq -r '.consistencyGroup // ""' <<<"$resp")"; CGERR="$(jq -r '.consistencyGroupError // ""' <<<"$resp")"
    while IFS= read -r d; do
      log "preflight: ignoring invalid iSCSI LIF address '$d'"
    done < <(jq -r '(.droppedLifs // [])[] | tostring | .[0:80]' <<<"$resp")
    if [[ "$SSM_ONLINE" == true ]]; then
      ips="$(jq -r '(.lifIps // [])[]' <<<"$resp")"
      if [[ -n "$ips" ]]; then
        # #328: one SSM command tests every LIF; the answer lists them in order (an unreadable one is false).
        list="$(printf "'%s'," $ips)"
        r="$(run_ps "$INSTANCE" "# preflight LIF reachability
ConvertTo-Json -Compress -InputObject @(@(${list%,}) | ForEach-Object { [bool](Test-NetConnection \$_ -Port 3260 -WarningAction SilentlyContinue).TcpTestSucceeded })" \
          | tr -d '\r\n' || true)"
        n="$(wc -w <<<"$ips")"
        LIFS="$(jq -c --argjson n "$n" 'if type == "array" and length == $n then map(. == true) else error end' \
          <<<"$r" 2>/dev/null || jq -cn --argjson n "$n" '[range($n) | false]')"
      fi
    fi
  fi
fi

# The facts onboarding.preflight checks; an empty value is null (unknown).
facts="$(jq -cn --arg dt "$DEPLOY" --argjson ssm "$SSM_ONLINE" --argjson mpio "$MPIO" --arg iqn "$IQN" \
  --arg iqna "$IQN_ACTUAL" --argjson luns "$LUNS" --argjson vols "$VOLS" --arg cg "$CGN" --arg cgerr "$CGERR" \
  --argjson lifs "$LIFS" --argjson sess "$SESS" --arg drs "$DRS" '{
    fsx_deployment_type: (if $dt == "" then null else $dt end), ssm_online: $ssm, mpio_claimed: $mpio,
    host_iqn: (if $iqn == "" then null else $iqn end), host_iqn_actual: (if $iqna == "" then null else $iqna end),
    igroup_lun_count: $luns, volume_names: $vols,
    consistency_group: (if $cg == "" then null else $cg end),
    consistency_group_error: (if $cgerr == "" then null else $cgerr end), lif_reachable: $lifs, iscsi_sessions: $sess,
    drs_agent_state: (if $drs == "" then null else $drs end)}')"

PYTHONPATH="$REPO_ROOT/src" exec python3 -m onboarding.preflight \
  ${PREFLIGHT_JSON_OUT:+--json-out "$PREFLIGHT_JSON_OUT"} <<<"$facts"
