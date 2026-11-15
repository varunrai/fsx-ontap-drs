#!/usr/bin/env bash
# Lab bootstrap after `terraform apply`:
#   wait for hostname -> MPIO (2 passes) -> LUNs/igroup/CG on FSxN -> iSCSI login -> format lab disks
#   -> register host record (validated against ONTAP) -> marker data for drill/recovery verification.
. "$(dirname "$0")/common.sh"

SRC="$(tf_out source_instance_id)"
HOST="$(tf_out source_hostname)"
IQN="iqn.1991-05.com.microsoft:$(tr '[:upper:]' '[:lower:]' <<<"$HOST")"
TARGETS="$(tf_out_json iscsi_ips | jq -r 'join(",")')"
DOC="$(tf_out lab_setup_document)"
SERVICES="${SERVICES:-}"   # e.g. SERVICES=MSSQLSERVER,SQLSERVERAGENT

log "waiting for $SRC in SSM and for the rename to $HOST (user data reboots once)"
for i in $(seq 1 30); do
  wait_ssm_online "$SRC"
  [[ "$(run_ps "$SRC" '$env:COMPUTERNAME' | tr -d '\r\n ')" == "$HOST" ]] && break
  sleep 30
done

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

log "lab_setup: LUNs, prod igroup, consistency group"
invoke_lambda "$(jq -cn --arg iqn "$IQN" '{action:"lab_setup",iqn:$iqn,igroup:"ig_app01",consistencyGroup:"cg_app01",
  luns:[{volume:"app01_data",name:"lun0",sizeGb:50,lunId:0},{volume:"app01_log",name:"lun0",sizeGb:20,lunId:1}]}')" | jq .

log "iSCSI login + lab disks"
run_doc "$SRC" "$DOC" "$(jq -cn --arg t "$TARGETS" '{IscsiTargets:[$t],Step:["connect"]}')"
run_doc "$SRC" "$DOC" '{"Step":["labdisks"]}'

log "register host record (validates the IQN maps production LUNs)"
SETTINGS="$(jq -cn --arg s "$SERVICES" '{consistencyGroup:"cg_app01", volumes:{DATA:"D",LOGS:"E"},
  services:($s | split(",") | map(select(length>0))), allowFenceStop:false, snapshotSelection:"latest"}')"
invoke_lambda "$(jq -cn --arg h "$HOST" --arg i "$SRC" --arg iqn "$IQN" --argjson s "$SETTINGS" \
  '{action:"register_source",hostname:$h,instanceId:$i,iqn:$iqn,settings:$s}')" | jq .

log "write marker data"
run_ps "$SRC" "Set-Content D:\\drs-marker.txt ('prod ' + (Get-Date -Format o)); Set-Content E:\\drs-marker.txt ('prod ' + (Get-Date -Format o)); Get-Content D:\\drs-marker.txt"

log "done. Next: scripts/install-drs-agent.sh then scripts/configure-drs.sh"
