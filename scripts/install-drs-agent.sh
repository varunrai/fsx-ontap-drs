#!/usr/bin/env bash
# Install the AWS Replication Agent on the source, replicating ONLY the boot disk (G-04).
# Usage: install-drs-agent.sh [instance-id] [hostname]
# Inputs: argument > env (SRC, HOST, DR_SUBNET_ID) > Terraform output in TF_DIR (lab defaults).
. "$(dirname "$0")/common.sh"

SRC="${1:-${SRC:-$(tf_out source_instance_id)}}"
HOST="${2:-${HOST:-$(tf_out source_hostname)}}"
DR_SUBNET_ID="${DR_SUBNET_ID:-$(tf_out dr_subnet_id)}"
[[ "$SRC" =~ ^i-[0-9a-f]{8,17}$ ]] || die "invalid instance id '$SRC'"
require_region
# REGION is the only value placed into the PowerShell source below; accept only a region name.
[[ "$REGION" =~ ^[a-z]{2}(-[a-z]+)+-[0-9]+$ ]] || die "invalid region '$REGION'"

# DRS must be initialized in the Region and have a replication template (staging subnet in the DR AZ).
if ! tpl="$(aws drs describe-replication-configuration-templates --output json 2>&1)"; then
  die "DRS not initialized in $REGION ($tpl). Run: aws drs initialize-service, then set manage_drs_replication_template=true and terraform apply"
fi
[[ "$(jq '.items | length' <<<"$tpl")" -gt 0 ]] || die "no DRS replication template; set manage_drs_replication_template=true and terraform apply"
# The account-wide template may belong to someone else; this server gets its own staging settings below.
# DRS service roles must exist inside their instance profiles, or replication stalls at
# AUTHENTICATE_WITH_SERVICE (lab finding L-10).
for p in AWSElasticDisasterRecoveryReplicationServerRole AWSElasticDisasterRecoveryConversionServerRole; do
  [[ "$(aws iam get-instance-profile --instance-profile-name "$p" --query 'length(InstanceProfile.Roles)' --output text 2>/dev/null)" == "1" ]] \
    || die "DRS instance profile $p has no role; recreate the DRS service roles and run: aws drs initialize-service"
done
PS=$(cat <<EOF
\$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'
\$boot = Get-Disk | Where-Object { \$_.IsBoot -or \$_.IsSystem } | Select-Object -First 1
if (-not \$boot -or \$boot.BusType -eq 'iSCSI') { throw 'boot disk not found or is iSCSI' }
# Use the installer's own path form (\\?\PhysicalDriveN, as printed by its auto-detection). '\\.\PHYSICALDRIVEN'
# did not match and replicated the boot disk twice; 'c:0' is rejected (lab findings, G-04).
\$dev = "\\\\?\\PhysicalDrive\$(\$boot.Number)"
Write-Output "replicating only \$dev (bus \$(\$boot.BusType)); iSCSI disks: \$((Get-Disk | ? BusType -eq 'iSCSI').Number -join ',')"
\$exe = "\$env:TEMP\\AwsReplicationWindowsInstaller.exe"
Invoke-WebRequest "https://aws-elastic-disaster-recovery-$REGION.s3.$REGION.amazonaws.com/latest/windows/AwsReplicationWindowsInstaller.exe" -OutFile \$exe
& \$exe --region $REGION --no-prompt --devices \$dev
if (\$LASTEXITCODE -ne 0) { throw "installer exit \$LASTEXITCODE" }
EOF
)
log "installing DRS agent on $SRC"
run_ps "$SRC" "$PS"

log "waiting for the source server to register"
for i in $(seq 1 30); do
  SID="$(source_server_id "$HOST")"
  [[ -n "$SID" ]] && break
  sleep 20
done
[[ -n "$SID" ]] || die "source server did not register with DRS"

log "per-server replication settings: staging in the DR subnet, private routing ($SID)"
aws drs update-replication-configuration --source-server-id "$SID" \
  --staging-area-subnet-id "$DR_SUBNET_ID" --data-plane-routing PRIVATE_IP --no-create-public-ip \
  --associate-default-security-group --replication-server-instance-type t3.medium \
  --default-large-staging-disk-type GP3 --query '{staging:stagingAreaSubnetId,routing:dataPlaneRouting}' --output json

log "verify replicated disks (expect exactly 1)"
aws drs describe-source-servers --filters "{\"sourceServerIDs\":[\"$SID\"]}" \
  --query 'items[0].sourceProperties.disks[].{device:deviceName,bytes:bytes}' --output table
