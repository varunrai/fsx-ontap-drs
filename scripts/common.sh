#!/usr/bin/env bash
# Shared helpers. Source from other scripts: . "$(dirname "$0")/common.sh"
set -euo pipefail
# The scripts use bash 4.4 features (${var^^}, mapfile -d, safe empty-array expansion); macOS ships bash 3.2.
(( BASH_VERSINFO[0] > 4 || (BASH_VERSINFO[0] == 4 && BASH_VERSINFO[1] >= 4) )) \
  || { echo "ERROR: bash >= 4.4 is required (this is ${BASH_VERSION});" \
         "on macOS install a newer bash, for example with Homebrew" >&2; exit 1; }

# AWS CLI v2 pages long output (less) when attached to a terminal, which would leave a script waiting for a
# keypress (#102: onboard.sh stopped at the DRS agent step). Never page; overrides cli_pager in the CLI config.
export AWS_PAGER=""

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TF_DIR="${TF_DIR:-$SCRIPT_DIR/../examples/lab}"

# tf_out <name> / tf_out_json <name>: a Terraform output of TF_DIR (raw text / JSON); fail when it does not exist.
tf_out() { terraform -chdir="$TF_DIR" output -raw "$1"; }
tf_out_json() { terraform -chdir="$TF_DIR" output -json "$1"; }
# tf_out_opt <name>: the output, or nothing. Terraform outputs are used only when the directory has state;
# existing-server users may have none.
tf_out_opt() { [[ -d "$TF_DIR" ]] && tf_out "$1" 2>/dev/null || true; }

# Region precedence: explicit REGION > Terraform output > AWS_REGION/AWS_DEFAULT_REGION (only if Terraform gives none).
# FN/PREFIX come from Terraform; override only via namespaced DRS_FSXN_FN / DRS_FSXN_PREFIX.
REGION="${REGION:-$(tf_out_opt region)}"
REGION="${REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
[[ -n "$REGION" ]] && export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
FN="${DRS_FSXN_FN:-$(tf_out_opt orchestrator_function)}"
PREFIX="${DRS_FSXN_PREFIX:-$(tf_out_opt param_prefix)}"

# host_key <hostname>: the normalised upper-case short name the Lambda stores host records under
# (SSM <prefix>/host/<key>).
host_key() { local h="${1%%.*}"; printf '%s' "${h^^}"; }

# host_backend <hostname>: the lab's orchestrator deployment that manages the host's file system, as a JSON object
# (Terraform output host_backends: function, param_prefix, fsx_file_system_id, iscsi_ips, ...). Empty when the
# output does not exist (a single-file-system lab state, or no Terraform): callers then use the defaults above.
host_backend() {
  local hb=""
  [[ -d "$TF_DIR" ]] && hb="$(tf_out_json host_backends 2>/dev/null || true)"
  jq -c --arg h "$(host_key "$1")" 'select(type == "object") | .[$h] // empty' <<<"${hb:-null}" 2>/dev/null || true
}

# A lab with several file systems has one orchestrator deployment per file system. When the caller names the host
# (DRS_FSXN_HOST) and did not pin the function or prefix itself, use the deployment of that host's file system.
if [[ -n "${DRS_FSXN_HOST:-}" ]]; then
  _hb="$(host_backend "$DRS_FSXN_HOST")"
  if [[ -n "$_hb" ]]; then
    [[ -n "${DRS_FSXN_FN:-}" ]] || FN="$(jq -r '.function' <<<"$_hb")"
    [[ -n "${DRS_FSXN_PREFIX:-}" ]] || PREFIX="$(jq -r '.param_prefix' <<<"$_hb")"
  fi
  unset _hb
fi

# log <text...>: a time-stamped line on stderr. die <text...>: log it as an ERROR and exit 1.
log() { printf '%s %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }
require_region() {
  [[ -n "$REGION" ]] || die "no region: pass --region, set REGION/AWS_REGION, or provide Terraform outputs in $TF_DIR"
}

# invoke_lambda '<json payload>' -> prints response payload; fails on FunctionError
invoke_lambda() {
  local out; out="$(mktemp)"
  local meta
  meta="$(aws lambda invoke --function-name "$FN" --cli-binary-format raw-in-base64-out \
    --cli-read-timeout 600 --payload "$1" "$out")" || { rm -f "$out"; die "aws lambda invoke $FN failed"; }
  if jq -e '.FunctionError' <<<"$meta" >/dev/null; then
    # The Lambda's own message goes into die's text too, so a caller that keeps the error shows the reason (#222).
    local why; why="$(jq -r '.errorMessage // empty' "$out" 2>/dev/null | head -c 300 || true)"
    cat "$out" >&2; rm -f "$out"; die "Lambda returned FunctionError${why:+: $why}"
  fi
  cat "$out"; rm -f "$out"
}

# require_instance_id <id>: ids reach AWS CLI filter shorthand (Key=InstanceIds,Values=...),
# so check the shape first.
require_instance_id() { [[ "${1:-}" =~ ^i-[0-9a-f]+$ ]] || die "invalid instance id '${1:-}' (expected i-<hex>)"; }

# wait_ssm_online <instance>: wait (up to 15 minutes) until the SSM agent of the instance reports Online.
wait_ssm_online() {
  local iid="$1" i
  require_instance_id "$iid"
  for i in $(seq 1 90); do
    [[ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$iid" \
      --query 'InstanceInformationList[0].PingStatus' --output text 2>/dev/null)" == "Online" ]] && return 0
    sleep 10
  done
  die "$iid not online in SSM"
}

# run_doc <instance> <document> '<parameters json>' -> waits and prints stdout
run_doc() {
  local iid="$1" doc="$2" params="$3" cid status i
  require_instance_id "$iid"
  cid="$(aws ssm send-command --instance-ids "$iid" --document-name "$doc" --parameters "$params" \
    --query Command.CommandId --output text)"
  for i in $(seq 1 180); do
    status="$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" \
      --query Status --output text 2>/dev/null || echo Pending)"
    case "$status" in
      Success) break ;;
      Failed|Cancelled|TimedOut)
        aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" \
          --query '[StandardOutputContent,StandardErrorContent]' --output text >&2
        log "ERROR: $doc $status"
        return 1 ;;
    esac
    sleep 10
  done
  aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" --query StandardOutputContent --output text
}

run_ps() { # run_ps <instance> '<powershell>'
  run_doc "$1" AWS-RunPowerShellScript "$(jq -cn --arg c "$2" '{commands:[$c]}')"
}

# boot_time <instance>: the Windows last boot time (ISO 8601), to tell that a reboot happened.
boot_time() { run_ps "$1" '(Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToString("o")' | tr -d '\r\n '; }

reboot_and_wait() { # reboot via the EC2 API and wait until the instance is back with a new boot time
  local iid="$1" before after i
  before="$(boot_time "$iid")"
  aws ec2 reboot-instances --instance-ids "$iid"
  log "rebooting $iid (boot time $before)"
  for i in $(seq 1 60); do
    sleep 20
    after="$(boot_time "$iid" 2>/dev/null || true)"
    [[ -n "$after" && "$after" != "$before" ]] && { log "$iid back (boot time $after)"; return 0; }
  done
  die "$iid did not come back after reboot"
}

source_server_id() { # by hostname hint (case-insensitive, FQDN or short name), excluding disconnected servers
  local host; host="$(tr '[:upper:]' '[:lower:]' <<<"$1")"
  aws drs describe-source-servers --filters '{}' --output json | jq -r --arg h "$host" '
    [.items[] | select(((.sourceProperties.identificationHints.hostname // "") | ascii_downcase | split(".")[0]) == $h)
      | select(.dataReplicationInfo.dataReplicationState != "DISCONNECTED")] | .[0].sourceServerID // empty'
}

source_server_by_instance() { # by EC2 instance id (unique), excluding disconnected servers
  aws drs describe-source-servers --filters '{}' --output json | jq -r --arg i "$1" '
    [.items[] | select(.sourceProperties.identificationHints.awsInstanceID == $i)
      | select(.dataReplicationInfo.dataReplicationState != "DISCONNECTED")] | .[0].sourceServerID // empty'
}

# ensure_replication_settings <source-server-id> <dr-subnet-id>: staging in the DR subnet, private routing,
# no public IP, no new disks. Changes nothing when they are already set.
# autoReplicateNewDisks must be off: "boot disk only" is just a choice made when the agent is installed. With the DRS
# default (on) the agent adopts any disk attached later, and a LUN added to a protected host was replicated like a
# boot disk (issue 131: 20 iSCSI LUNs, replication stalled).
ensure_replication_settings() {
  local cur
  cur="$(aws drs get-replication-configuration --source-server-id "$1" --output json)"
  if jq -e --arg s "$2" '.stagingAreaSubnetId == $s and .dataPlaneRouting == "PRIVATE_IP"
      and .createPublicIP == false and .autoReplicateNewDisks == false' <<<"$cur" >/dev/null; then
    log "replication settings already set ($1: staging $2, private routing, new disks not replicated)"; return 0
  fi
  log "per-server replication settings: staging in the DR subnet, private routing, new disks not replicated ($1)"
  aws drs update-replication-configuration --source-server-id "$1" \
    --staging-area-subnet-id "$2" --data-plane-routing PRIVATE_IP --no-create-public-ip --no-auto-replicate-new-disks \
    --associate-default-security-group --replication-server-instance-type t3.medium \
    --default-large-staging-disk-type GP3 --query '{staging:stagingAreaSubnetId,routing:dataPlaneRouting}' --output json
}
