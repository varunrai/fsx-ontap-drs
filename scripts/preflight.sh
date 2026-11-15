#!/usr/bin/env bash
# Preflight for an existing Windows iSCSI server before onboarding.
# Gathers facts (AWS CLI, SSM, optional Lambda ontap_get) and hands them to onboarding.preflight.
usage() {
  cat <<USAGE
Usage: $0 <instance-id> --fsx-id <fs-...> [--cg <name>] [--iqn <iqn>] [--region <r>]
  <instance-id>   EC2 instance id of the existing server
  --fsx-id        FSx for ONTAP file system id (required)
  --cg            consistency group name (otherwise discovered from ONTAP when available)
  --iqn           host IQN (otherwise read from the instance over SSM)
  --region        AWS region (otherwise REGION/AWS_REGION or Terraform outputs)
USAGE
}
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
[[ $# -ge 1 && "$1" != -* ]] || { usage >&2; exit 2; }
INSTANCE="$1"; shift
[[ "$INSTANCE" =~ ^i-[0-9a-f]{8,17}$ ]] || { echo "invalid instance id '$INSTANCE'" >&2; usage >&2; exit 2; }
FSX_ID="" CG="" IQN=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --fsx-id) FSX_ID="${2:-}"; shift 2 ;;
    --cg)     CG="${2:-}"; shift 2 ;;
    --iqn)    IQN="${2:-}"; shift 2 ;;
    --region) REGION="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[[ -n "$FSX_ID" ]] || { usage >&2; exit 2; }

. "$(dirname "$0")/common.sh"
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

MPIO=null HOSTNAME_HINT=""
if [[ "$SSM_ONLINE" == true ]]; then
  log "guest facts over SSM"
  state="$(run_ps "$INSTANCE" "\$f = (Get-WindowsFeature Multipath-IO).Installed
if (-not \$f -or -not (Get-Command Get-MSDSMSupportedHW -ErrorAction SilentlyContinue)) { 'none'; exit }
if (Get-MSDSMSupportedHW | ? { \$_.VendorId -eq 'MSFT2005' -and \$_.ProductId -eq 'iSCSIBusType_0x9' }) { 'claimed' } else { 'installed' }" | tr -d '\r\n ' || true)"
  [[ "$state" == "claimed" ]] && MPIO=true || { [[ -n "$state" ]] && MPIO=false; }
  [[ -n "$IQN" ]] || IQN="$(run_ps "$INSTANCE" "(Get-InitiatorPort | ? ConnectionType -eq 'iSCSI').NodeAddress" | tr -d '\r\n ' || true)"
  HOSTNAME_HINT="$(run_ps "$INSTANCE" '$env:COMPUTERNAME' | tr -d '\r\n ' || true)"
fi

DRS=""
[[ -n "$HOSTNAME_HINT" ]] && SID="$(source_server_id "$HOSTNAME_HINT" 2>/dev/null || true)" || SID=""
[[ -n "${SID:-}" ]] && DRS="$(aws drs describe-source-servers --filters "{\"sourceServerIDs\":[\"$SID\"]}" \
  --query 'items[0].dataReplicationInfo.dataReplicationState' --output text 2>/dev/null || true)"
[[ "$DRS" == "None" ]] && DRS=""

# ONTAP-side facts: read-only Lambda ontap_get (needs the orchestrator deployed; otherwise left unknown -> warn).
LUNS=null VOLS=null CGN="${CG:-}" LIFS=null
if [[ -n "${FN:-}" && -n "$IQN" ]]; then
  log "ONTAP facts via Lambda ontap_get"
  maps="$(invoke_lambda '{"action":"ontap_get","path":"/protocols/san/lun-maps","params":{"fields":"lun.name,igroup.name,igroup.initiators"}}' 2>/dev/null || true)"
  if [[ -n "$maps" ]]; then
    mine="$(jq -c --arg iqn "$IQN" '[(.records // [])[] | select([.igroup.initiators[]?.name] | index($iqn))]' <<<"$maps" 2>/dev/null || true)"
    if [[ -n "$mine" ]]; then
      LUNS="$(jq 'length' <<<"$mine")"
      VOLS="$(jq -c '[.[].lun.name | split("/")[2]] | unique' <<<"$mine")"
    fi
  fi
  if [[ -z "$CGN" && "$VOLS" != null ]]; then
    cgs="$(invoke_lambda '{"action":"ontap_get","path":"/application/consistency-groups","params":{"fields":"name,volumes.name"}}' 2>/dev/null || true)"
    [[ -n "$cgs" ]] && CGN="$(jq -r --argjson v "$VOLS" '[(.records // [])[] | select([.volumes[]?.name] as $n | $v | any(. as $x | $n | index($x)))] | .[0].name // empty' <<<"$cgs" 2>/dev/null || true)"
  fi
  if [[ "$SSM_ONLINE" == true ]]; then
    ips="$(invoke_lambda '{"action":"ontap_get","path":"/network/ip/interfaces","params":{"services":"data_iscsi","fields":"ip.address"}}' 2>/dev/null \
      | jq -r '(.records // [])[].ip.address' 2>/dev/null || true)"
    if [[ -n "$ips" ]]; then
      LIFS="$(for ip in $ips; do
        r="$(run_ps "$INSTANCE" "(Test-NetConnection $ip -Port 3260 -WarningAction SilentlyContinue).TcpTestSucceeded" | tr -d '\r\n ' || true)"
        [[ "${r,,}" == "true" ]] && echo true || echo false
      done | jq -s -c .)"
    fi
  fi
fi

facts="$(jq -cn --arg dt "$DEPLOY" --argjson ssm "$SSM_ONLINE" --argjson mpio "$MPIO" --arg iqn "$IQN" \
  --argjson luns "$LUNS" --argjson vols "$VOLS" --arg cg "$CGN" --argjson lifs "$LIFS" --arg drs "$DRS" '{
    fsx_deployment_type: (if $dt == "" then null else $dt end), ssm_online: $ssm, mpio_claimed: $mpio,
    host_iqn: (if $iqn == "" then null else $iqn end), igroup_lun_count: $luns, volume_names: $vols,
    consistency_group: (if $cg == "" then null else $cg end), lif_reachable: $lifs,
    drs_agent_state: (if $drs == "" then null else $drs end)}')"

PYTHONPATH="$REPO_ROOT/src" exec python3 -m onboarding.preflight <<<"$facts"
