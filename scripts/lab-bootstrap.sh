#!/usr/bin/env bash
# Lab bootstrap of one lab source after `terraform apply` (lab-up.sh runs it once per source, in parallel):
#   wait for hostname -> MPIO (up to 3 passes) -> LUNs/igroup on FSxN -> iSCSI login -> format lab disks
#   -> marker data for drill/recovery verification. The host record is written by onboard.sh.
# Usage: lab-bootstrap.sh [--host <HOST>]   (default: the primary source, Terraform output source_hostname)
# Names per host (hyphens become underscores in ONTAP names): volume <host>_data holding lun0 (DATA) and lun1 (LOGS),
# igroup ig_<host>, IQN iqn.1991-05.com.microsoft:<host>. No consistency group (#196).
HOST_ARG=""
case "${1:-}" in
  --host) [[ -n "${2:-}" ]] || { echo "lab-bootstrap.sh: --host needs a value" >&2; exit 2; }; HOST_ARG="$2" ;;
  "") ;;
  *) echo "Usage: $0 [--host <HOST>]" >&2; exit 2 ;;
esac
. "$(dirname "$0")/common.sh"

HOST="$(tr '[:lower:]' '[:upper:]' <<<"${HOST_ARG:-$(tf_out source_hostname)}")"
SOURCES="$(tf_out_json sources 2>/dev/null || true)"
SRC="$(jq -r --arg h "$HOST" '.[$h] // empty' <<<"$SOURCES" 2>/dev/null || true)"
[[ -n "$SRC" ]] || { [[ "$HOST" == "$(tf_out source_hostname)" ]] && SRC="$(tf_out source_instance_id)"; }
[[ -n "$SRC" ]] || die "host $HOST is not a lab source (Terraform output sources)"
LC="$(tr '[:upper:]' '[:lower:]' <<<"$HOST")" NM="$(tr '[:upper:]-' '[:lower:]_' <<<"$HOST")"
IQN="iqn.1991-05.com.microsoft:$LC"
TARGETS="$(tf_out_json iscsi_ips | jq -r 'join(",")')"
# The source's file system (#125): its registry name for lab_setup, and its iSCSI endpoints.
HB="$(host_backend "$HOST")"
if [[ -n "$HB" ]]; then
  FN="$(jq -r '.function' <<<"$HB")"
  BACKEND="$(jq -r '.backend // empty' <<<"$HB")"
  TARGETS="$(jq -r '.iscsi_ips | join(",")' <<<"$HB")"
  log "$HOST is on file system $(jq -r '.fsx_file_system_id' <<<"$HB") (backend ${BACKEND:-none}, orchestrator $FN)"
fi
DOC="$(tf_out lab_setup_document)"

log "waiting for $SRC in SSM and for the rename to $HOST (user data reboots once)"
renamed=false
for i in $(seq 1 30); do
  wait_ssm_online "$SRC"
  [[ "$(run_ps "$SRC" '$env:COMPUTERNAME' | tr -d '\r\n ')" == "$HOST" ]] && { renamed=true; break; }
  sleep 30
done
# #320: carrying on would run the MPIO reboots on a server that has the wrong hostname
$renamed || die "$SRC was not renamed to $HOST after 30 checks (about 15 minutes); check its user data"


# mpio_state: none (MPIO not installed), installed (not claiming iSCSI yet) or claimed
mpio_state() {
  run_ps "$SRC" "\$f = (Get-WindowsFeature Multipath-IO).Installed
if (-not \$f -or -not (Get-Command Get-MSDSMSupportedHW -ErrorAction SilentlyContinue)) { 'none'; exit }
if (Get-MSDSMSupportedHW | ? { \$_.VendorId -eq 'MSFT2005' -and \$_.ProductId -eq 'iSCSIBusType_0x9' }) { 'claimed' } else { 'installed' }" | tr -d '\r\n '
}

log "MPIO: install, then claim iSCSI; reboot after each pass (idempotent)"
for pass in 1 2 3; do
  state="$(mpio_state)"; log "MPIO state: $state"
  [[ "$state" == "claimed" ]] && break
  run_doc "$SRC" "$DOC" '{"Step":["mpio"]}' >/dev/null   # feature install can take ~15 min on a fresh image
  reboot_and_wait "$SRC"
done
[[ "$(mpio_state)" == "claimed" ]] || die "MPIO is not claiming iSCSI devices"

actual_iqn="$(run_ps "$SRC" "(Get-InitiatorPort | ? ConnectionType -eq 'iSCSI').NodeAddress" | tr -d '\r\n ')"
[[ "$actual_iqn" == "$IQN" ]] || die "source IQN '$actual_iqn' != expected '$IQN'"

# #196: both LUNs in one volume and no consistency group: a volume snapshot is consistent across its LUNs, and
# ONTAP cannot lock snapshots on consistency-group members.
log "lab_setup: LUNs (one volume), prod igroup"
invoke_lambda "$(with_backend "$(jq -cn --arg iqn "$IQN" --arg n "$NM" '{action:"lab_setup",iqn:$iqn,igroup:("ig_" + $n),
  luns:[{volume:($n + "_data"),name:"lun0",sizeGb:50,lunId:0},
        {volume:($n + "_data"),name:"lun1",sizeGb:20,lunId:1}]}')")" | jq .

log "iSCSI login + lab disks"
run_doc "$SRC" "$DOC" "$(jq -cn --arg t "$TARGETS" '{IscsiTargets:[$t],Step:["connect"]}')"
run_doc "$SRC" "$DOC" '{"Step":["labdisks"]}'

log "write marker data"
run_ps "$SRC" "Set-Content D:\\drs-marker.txt ('prod ' + (Get-Date -Format o)); Set-Content E:\\drs-marker.txt ('prod ' + (Get-Date -Format o)); Get-Content D:\\drs-marker.txt"

log "done: $HOST prepared. Next: scripts/onboard.sh (lab-up.sh runs it for the primary source)"
