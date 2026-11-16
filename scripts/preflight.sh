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
# Same query shapes as the orchestrator (ontap.py): igroups by initiator, lun-maps by igroup name (the igroup
# object in a lun-map has only name/uuid, never its initiators), volumes from the /vol/<volume>/... LUN path.
# A failed call is logged on one line to stderr and the fact stays unknown.
ontap_get() { # ontap_get <path> '<params json>' -> response body on stdout; non-zero (and one log line) on failure
  local body err rc=0
  err="$(mktemp)"
  body="$(invoke_lambda "$(jq -cn --arg p "$1" --argjson q "$2" '{action:"ontap_get", path:$p, params:$q}')" 2>"$err")" || rc=$?
  if [[ $rc -ne 0 ]] || ! jq -e 'type == "object" and (has("error") | not)' <<<"$body" >/dev/null 2>&1; then
    log "preflight: ONTAP GET $1 failed: $(head -c 200 "$err" | tr '\r\n' '  ' | sed 's/  */ /g') (fact left unknown)"
    rm -f "$err"; return 1
  fi
  rm -f "$err"; printf '%s' "$body"
}
FACTS="$REPO_ROOT/src"
LUNS=null VOLS=null CGN="${CG:-}" LIFS=null
if [[ -n "${FN:-}" && -n "$IQN" ]]; then
  log "ONTAP facts via Lambda ontap_get"
  if igroups="$(ontap_get /protocols/san/igroups "$(jq -cn --arg i "$IQN" '{"initiators.name": $i, fields: "name,uuid"}')")"; then
    maps='[]' mapsok=true
    while IFS= read -r g; do
      [[ -n "$g" ]] || continue
      if m="$(ontap_get /protocols/san/lun-maps "$(jq -cn --arg g "$g" '{"igroup.name": $g, fields: "lun.name,igroup.name"}')")"; then
        maps="$(jq -c --argjson m "$m" '. + [$m]' <<<"$maps")"
      else
        mapsok=false
      fi
    done < <(jq -r '(.records // [])[].name' <<<"$igroups")
    [[ "$mapsok" == true ]] || maps='[null]'
    res="$(jq -cn --argjson i "$igroups" --argjson m "$maps" '{igroups: $i, maps: $m}' \
      | PYTHONPATH="$FACTS" python3 -m onboarding.ontap_facts luns || true)"
    if [[ -n "$res" ]]; then
      LUNS="$(jq -c '.luns' <<<"$res")"; VOLS="$(jq -c '.volumes' <<<"$res")"
    fi
  fi
  if [[ -z "$CGN" && "$VOLS" != null && "$VOLS" != "[]" ]]; then
    if cgs="$(ontap_get /application/consistency-groups '{"fields":"name,volumes.name"}')"; then
      CGN="$(jq -cn --argjson c "$cgs" --argjson v "$VOLS" '{cgs: $c, volumes: $v}' \
        | PYTHONPATH="$FACTS" python3 -m onboarding.ontap_facts cg || true)"
    fi
  fi
  if [[ "$SSM_ONLINE" == true ]]; then
    if lifresp="$(ontap_get /network/ip/interfaces '{"services":"data_iscsi","fields":"ip.address"}')"; then
      ips="$(PYTHONPATH="$FACTS" python3 -m onboarding.ontap_facts lifs <<<"$lifresp" || true)"  # IPv4 only (warns on stderr)
      if [[ -n "$ips" ]]; then
        LIFS="$(for ip in $ips; do
          r="$(run_ps "$INSTANCE" "(Test-NetConnection $ip -Port 3260 -WarningAction SilentlyContinue).TcpTestSucceeded" | tr -d '\r\n ' || true)"
          [[ "${r,,}" == "true" ]] && echo true || echo false
        done | jq -s -c .)"
      fi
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
