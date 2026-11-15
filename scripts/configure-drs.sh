#!/usr/bin/env bash
# Configure DRS for the source server:
#  - launch settings (no private IP copy, started, no right-sizing)
#  - EC2 launch template: DR AZ subnet, ISOLATED SG (HTTPS only, G-01/G-25), recovery instance profile
#  - post-launch action -> SSM Command trigger (runs on the launched instance, starts the attach
#    Automation for itself and returns its result). DRS has no documented DYNAMIC value for the
#    launched instance ID (lab finding L-11), so no parameters are passed. Per-host options
#    (allowFenceStop, snapshotSelection, ...) live in the host record (register_source).
#  - instance type = the source's type (DRS's default template uses c5.xlarge, and right-sizing NONE
#    keeps it; lab finding L-28). INSTANCE_TYPE overrides it.
# Env: LAUNCH_SUBNET_ID overrides the target subnet (default: DR subnet; failback: production subnet).
. "$(dirname "$0")/common.sh"

HOST="$(tf_out source_hostname)"
SID="${SID:-$(source_server_id "$HOST")}"
[[ -n "$SID" && "$SID" != "None" ]] || die "source server for $HOST not found in DRS"
DOC="$(tf_out post_launch_document)"
ACTION_ID_FILE="$SCRIPT_DIR/.launch-action-id-$SID"
ACTION_ID="$(cat "$ACTION_ID_FILE" 2>/dev/null || uuidgen | tr '[:upper:]' '[:lower:]')"
echo "$ACTION_ID" >"$ACTION_ID_FILE"

log "source server $SID"
aws drs update-launch-configuration --source-server-id "$SID" --no-copy-private-ip --copy-tags \
  --launch-disposition STARTED --target-instance-type-right-sizing-method NONE \
  --post-launch-enabled >/dev/null

LT="$(aws drs get-launch-configuration --source-server-id "$SID" --query ec2LaunchTemplateID --output text)"
TYPE="${INSTANCE_TYPE:-$(aws ec2 describe-instances --instance-ids "$(tf_out source_instance_id)" \
  --query 'Reservations[0].Instances[0].InstanceType' --output text)}"
# LAUNCH_SUBNET_ID overrides the target subnet, e.g. the production subnet for a failback launch (T-21).
DATA="$(jq -cn --arg subnet "${LAUNCH_SUBNET_ID:-$(tf_out dr_subnet_id)}" --arg sg "$(tf_out isolated_security_group_id)" \
  --arg prof "$(tf_out recovery_instance_profile)" --arg type "$TYPE" \
  '{InstanceType:$type, NetworkInterfaces:[{DeviceIndex:0,SubnetId:$subnet,Groups:[$sg],AssociatePublicIpAddress:false}],
    IamInstanceProfile:{Name:$prof}, MetadataOptions:{HttpTokens:"required"}}')"
VER="$(aws ec2 create-launch-template-version --launch-template-id "$LT" --source-version '$Default' \
  --launch-template-data "$DATA" --query LaunchTemplateVersion.VersionNumber --output text)"
aws ec2 modify-launch-template --launch-template-id "$LT" --default-version "$VER" >/dev/null
log "launch template $LT default version $VER ($TYPE, isolated SG, DR subnet)"


aws drs put-launch-action --resource-id "$SID" --action-id "$ACTION_ID" --action-code "$DOC" \
  --action-version '$DEFAULT' --active --no-optional --order 2000 --category CONFIGURATION \
  --name "FSxN attach LUNs" --description "Drill: FlexClones. Recovery: fence and attach production LUNs." \
  | jq '{actionId,actionCode,type,parameters}'

log "launch actions now:"
aws drs list-launch-actions --resource-id "$SID" --query 'items[].{name:name,order:order,type:type,params:parameters}' --output json
