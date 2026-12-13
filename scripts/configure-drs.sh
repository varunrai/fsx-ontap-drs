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
# Inputs: env > Terraform output in TF_DIR (lab defaults): DRS_FSXN_HOST, DRS_FSXN_SRC (only for the
#   instance type), DRS_FSXN_SID,
#   DR_SUBNET_ID, ISOLATED_SG_ID, RECOVERY_INSTANCE_PROFILE, POST_LAUNCH_DOC.
#   LAUNCH_SUBNET_ID overrides the target subnet (default: DR subnet; failback: production subnet).
# Idempotent: each setting is read first and written only when it differs (no new template version).
. "$(dirname "$0")/common.sh"

HOST="${DRS_FSXN_HOST:-$(tf_out source_hostname)}"   # generic HOST env is ignored
SID="${DRS_FSXN_SID:-$(source_server_id "$HOST" "${DRS_FSXN_SRC:-$(tf_out_opt source_instance_id)}")}"
[[ -n "$SID" && "$SID" != "None" ]] || die "source server for $HOST not found in DRS"
DOC="${POST_LAUNCH_DOC:-$(tf_out post_launch_document)}"
# LAUNCH_SUBNET_ID overrides the target subnet, e.g. the production subnet for a failback launch (T-21).
SUBNET="${LAUNCH_SUBNET_ID:-${DR_SUBNET_ID:-$(tf_out dr_subnet_id)}}"
SG="${ISOLATED_SG_ID:-$(tf_out isolated_security_group_id)}"
PROF="${RECOVERY_INSTANCE_PROFILE:-$(tf_out recovery_instance_profile)}"
ACTION_NAME="FSxN attach LUNs"
ACTION_ID_FILE="${ACTION_ID_DIR:-$SCRIPT_DIR}/.launch-action-id-$SID"

log "source server $SID"
CFG="$(aws drs get-launch-configuration --source-server-id "$SID" --output json)"
if jq -e '.copyPrivateIp == false and .copyTags == true and .launchDisposition == "STARTED"
    and .targetInstanceTypeRightSizingMethod == "NONE" and .postLaunchEnabled == true' <<<"$CFG" >/dev/null; then
  log "launch settings already set"
else
  aws drs update-launch-configuration --source-server-id "$SID" --no-copy-private-ip --copy-tags \
    --launch-disposition STARTED --target-instance-type-right-sizing-method NONE \
    --post-launch-enabled >/dev/null
fi

LT="$(jq -r .ec2LaunchTemplateID <<<"$CFG")"
TYPE="${INSTANCE_TYPE:-$(aws ec2 describe-instances --instance-ids "${DRS_FSXN_SRC:-$(tf_out source_instance_id)}" \
  --query 'Reservations[0].Instances[0].InstanceType' --output text)}"
DATA="$(jq -cn --arg subnet "$SUBNET" --arg sg "$SG" --arg prof "$PROF" --arg type "$TYPE" \
  '{InstanceType:$type,
    NetworkInterfaces:[{DeviceIndex:0,SubnetId:$subnet,Groups:[$sg],AssociatePublicIpAddress:false}],
    IamInstanceProfile:{Name:$prof}, MetadataOptions:{HttpTokens:"required"}}')"
CUR="$(aws ec2 describe-launch-template-versions --launch-template-id "$LT" --versions '$Default' \
  --query 'LaunchTemplateVersions[0].LaunchTemplateData' --output json)"
# The default version already matches DATA: same type, subnet, isolated SG, no public IP, IMDSv2, profile
# (DRS may store the profile by ARN instead of by name).
if jq -e --argjson w "$DATA" '(.NetworkInterfaces // [])[0] as $n | $w.NetworkInterfaces[0] as $m
    | .InstanceType == $w.InstanceType and $n.SubnetId == $m.SubnetId and (($n.Groups // []) | sort) == $m.Groups
    and $n.AssociatePublicIpAddress == false and .MetadataOptions.HttpTokens == "required"
    and (.IamInstanceProfile.Name == $w.IamInstanceProfile.Name
         or ((.IamInstanceProfile.Arn // "") | endswith("/" + $w.IamInstanceProfile.Name)))' <<<"$CUR" >/dev/null; then
  log "launch template $LT default version already set ($TYPE, isolated SG, $SUBNET)"
else
  VER="$(aws ec2 create-launch-template-version --launch-template-id "$LT" --source-version '$Default' \
    --launch-template-data "$DATA" --query LaunchTemplateVersion.VersionNumber --output text)"
  aws ec2 modify-launch-template --launch-template-id "$LT" --default-version "$VER" >/dev/null
  log "launch template $LT default version $VER ($TYPE, isolated SG, $SUBNET)"
fi

# Reuse the existing action's ID (from DRS, else the local file) so a rerun updates rather than duplicates.
ACT="$(aws drs list-launch-actions --resource-id "$SID" --output json \
  | jq -c --arg n "$ACTION_NAME" '[(.items // [])[] | select(.name == $n)] | .[0] // empty')"
if [[ -n "$ACT" ]] && jq -e --arg doc "$DOC" '.actionCode == $doc and .actionVersion == "$DEFAULT" and .active == true
    and .optional == false and .order == 2000 and .category == "CONFIGURATION"' <<<"$ACT" >/dev/null; then
  log "post-launch action already set ($DOC)"
else
  ACTION_ID="$(jq -r '.actionId // empty' <<<"${ACT:-null}")"
  ACTION_ID="${ACTION_ID:-$(cat "$ACTION_ID_FILE" 2>/dev/null || uuidgen | tr '[:upper:]' '[:lower:]')}"
  echo "$ACTION_ID" >"$ACTION_ID_FILE"
  aws drs put-launch-action --resource-id "$SID" --action-id "$ACTION_ID" --action-code "$DOC" \
    --action-version '$DEFAULT' --active --no-optional --order 2000 --category CONFIGURATION \
    --name "$ACTION_NAME" --description "Drill: FlexClones. Recovery: fence and attach production LUNs." \
    | jq '{actionId,actionCode,type,parameters}'
fi

log "launch actions now:"
aws drs list-launch-actions --resource-id "$SID" \
  --query 'items[].{name:name,order:order,type:type,params:parameters}' --output json
