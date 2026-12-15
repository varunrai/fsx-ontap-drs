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
# #281: the scripts parse JSON from calls that name no --output; a profile with output = text, table or yaml must not
# change what they read (a Lambda FunctionError was read as success). Overrides the output setting of the profile.
export AWS_DEFAULT_OUTPUT=json

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$SCRIPT_DIR/names.sh"   # valid_backend_name, host_key
TF_DIR="${TF_DIR:-$SCRIPT_DIR/../examples/lab}"

# tf_out <name> / tf_out_json <name>: a Terraform output of TF_DIR (raw text / JSON); fail when it does not exist.
# #328: every output is read once, here in the sourcing shell, so the command substitutions that call tf_out
# (subshells) all see it; a name it lacks falls back to its own terraform output call. tf_out_reload after a change.
_TF_OUTPUTS=""
tf_out_reload() {
  _TF_OUTPUTS="$( { [[ -d "$TF_DIR" ]] && terraform -chdir="$TF_DIR" output -json 2>/dev/null; } || true)"
  jq -e 'type == "object"' <<<"$_TF_OUTPUTS" >/dev/null 2>&1 || _TF_OUTPUTS=""
}
tf_out() {
  local v
  if [[ -n "$_TF_OUTPUTS" ]] && v="$(jq -er --arg n "$1" '.[$n].value
      | if type == "string" or type == "number" or type == "boolean" then tostring else error("not a primitive") end' \
      <<<"$_TF_OUTPUTS" 2>/dev/null)"; then
    printf '%s' "$v"; return 0
  fi
  terraform -chdir="$TF_DIR" output -raw "$1"
}
tf_out_json() {
  local v
  if [[ -n "$_TF_OUTPUTS" ]] && v="$(jq -ec --arg n "$1" '.[$n] | select(. != null) | .value' <<<"$_TF_OUTPUTS" 2>/dev/null)"; then
    printf '%s\n' "$v"; return 0
  fi
  terraform -chdir="$TF_DIR" output -json "$1"
}
tf_out_reload
# tf_out_opt <name>: the output, or nothing. Terraform outputs are used only when the directory has state;
# existing-server users may have none.
tf_out_opt() { [[ -d "$TF_DIR" ]] && tf_out "$1" 2>/dev/null || true; }

# Region precedence: explicit REGION > Terraform output > AWS_REGION/AWS_DEFAULT_REGION (only if Terraform gives none).
# FN/PREFIX come from Terraform; override only via namespaced DRS_FSXN_FN / DRS_FSXN_PREFIX.
REGION="${REGION:-$(tf_out_opt region)}"
REGION="${REGION:-${AWS_REGION:-${AWS_DEFAULT_REGION:-}}}"
[[ -n "$REGION" ]] && export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
FN="${DRS_FSXN_FN:-$(tf_out_opt orchestrator_function)}"
# Two prefixes (#125): DEPLOY_PREFIX is the deployment's (/<name_prefix>: the backend registry <prefix>/backends, the
# DiskReport association and the disk reports); PREFIX is where the host records of the chosen file system live.
# They are the same in the single form and for the file system "default"; resolve_backend sets PREFIX otherwise.
DEPLOY_PREFIX="${DRS_FSXN_PREFIX:-$(tf_out_opt param_prefix)}"
DEPLOY_PREFIX="${DEPLOY_PREFIX%/}"
PREFIX="$DEPLOY_PREFIX"
# BACKEND: the registry name of the file system this run works on (--backend, DRS_FSXN_BACKEND, or the lab's
# host_backends for DRS_FSXN_HOST). Empty: resolve_backend decides, or no "backend" is sent.
BACKEND="${DRS_FSXN_BACKEND:-}"

# host_key <hostname>: the normalised upper-case short name the Lambda stores host records under
# (SSM <prefix>/host/<key>).

# host_backend <hostname>: the lab's view of the host's file system, as a JSON object (Terraform output
# host_backends: backend = its registry name, function = the one orchestrator Lambda, param_prefix,
# fsx_file_system_id, iscsi_ips, ...). Empty when the output does not exist (no Terraform): callers then use the
# defaults above.
host_backend() {
  local hb=""
  [[ -d "$TF_DIR" ]] && hb="$(tf_out_json host_backends 2>/dev/null || true)"
  jq -c --arg h "$(host_key "$1")" 'select(type == "object") | .[$h] // empty' <<<"${hb:-null}" 2>/dev/null || true
}

# When the caller names a lab host (DRS_FSXN_HOST) and did not pin the function or the backend itself, use the
# host's file system (host_backends): its registry name, and the orchestrator Lambda.
# use_host_backend <hostname>: HB = the host's host_backends entry (empty without one); FN and BACKEND from it unless
# DRS_FSXN_FN or a backend already chose them. lab-bootstrap.sh calls it for the host it prepares.
use_host_backend() {
  HB="$(host_backend "$1")"
  [[ -n "$HB" ]] || return 0
  [[ -n "${DRS_FSXN_FN:-}" ]] || FN="$(jq -r '.function' <<<"$HB")"
  [[ -n "$BACKEND" ]] || BACKEND="$(jq -r '.backend // empty' <<<"$HB")"
}
HB=""
if [[ -n "${DRS_FSXN_HOST:-}" ]]; then use_host_backend "$DRS_FSXN_HOST"; fi


# resolve_backend: choose the file system this run works on from the backend registry $DEPLOY_PREFIX/backends and
# set BACKEND, PREFIX (its host records) and FSX_ID; die when it cannot be told. Call it before FSX_ID gets a
# Terraform default: only an FSx id the caller gave may select the file system (a default one would quietly pick
# the primary's).
#   - no registry (ParameterNotFound): the single form; BACKEND must be empty or "default", and none is sent
#   - any other read error: die (fail closed; the caller needs ssm:GetParameter on the parameter)
#   - no name: the entry whose fsxId is FSX_ID (die when several share it: one file system, several SVMs, #237, or
#     when none has it), else the only entry, else die listing the names
resolve_backend() {
  local param="$DEPLOY_PREFIX/backends" reg err names entry fsx
  [[ -n "$DEPLOY_PREFIX" ]] || die "no SSM prefix: pass --param-prefix or set TF_DIR to a deployed example"
  err="$(mktemp)"
  if ! reg="$(aws ssm get-parameter --name "$param" --query Parameter.Value --output text 2>"$err")"; then
    if grep -q 'ParameterNotFound' "$err"; then
      rm -f "$err"
      [[ -z "$BACKEND" || "$BACKEND" == default ]] \
        || die "backend '$BACKEND' given, but $param does not exist (single file system deployment)"
      BACKEND="" PREFIX="$DEPLOY_PREFIX"
      return 0
    fi
    local why; why="$(grep -m1 . "$err" || true)"; rm -f "$err"
    die "could not read the backend registry $param (${why:-no error text}); the caller needs ssm:GetParameter on it"
  fi
  rm -f "$err"
  jq -e 'type == "object" and length > 0' <<<"$reg" >/dev/null 2>&1 || die "$param is not a backend registry: ${reg:0:200}"
  names="$(jq -r 'keys | join(", ")' <<<"$reg")"
  if [[ -z "$BACKEND" && -n "${FSX_ID:-}" ]]; then
    local matches
    matches="$(jq -r --arg f "$FSX_ID" '[to_entries[] | select(.value.fsxId == $f) | .key] | join(", ")' <<<"$reg")"
    if [[ -n "$matches" && "$matches" != *,* ]]; then BACKEND="$matches"
    elif [[ -n "$matches" ]]; then
      # #237: one file system with several SVMs is several entries with the same fsxId; the id cannot choose.
      die "file system $FSX_ID serves several entries in $param: $matches; name one with --backend NAME"
    elif [[ "$(jq 'length' <<<"$reg")" != 1 ]]; then
      # An FSx id that selects nothing is the error to name, not the missing --backend (one entry: the check below).
      die "file system $FSX_ID is not in $param ($(jq -r 'to_entries | map("\(.key)=\(.value.fsxId // "?")")
        | join(", ")' <<<"$reg")); check the FSx id or name the file system with --backend NAME"
    fi
  fi
  if [[ -z "$BACKEND" ]]; then
    [[ "$(jq 'length' <<<"$reg")" == 1 ]] \
      || die "several file systems in $param: $names; name one with --backend NAME or DRS_FSXN_BACKEND"
    BACKEND="$(jq -r 'keys[0]' <<<"$reg")"
  fi
  entry="$(jq -c --arg b "$BACKEND" '.[$b] // empty' <<<"$reg")"
  [[ -n "$entry" ]] || die "backend '$BACKEND' is not in $param (file systems: $names)"
  PREFIX="$(jq -r '.paramPrefix // empty' <<<"$entry")"; PREFIX="${PREFIX%/}"
  [[ -n "$PREFIX" ]] || die "backend '$BACKEND' in $param has no paramPrefix"
  fsx="$(jq -r '.fsxId // empty' <<<"$entry")"
  if [[ -z "${FSX_ID:-}" ]]; then FSX_ID="$fsx"
  elif [[ -n "$fsx" && "$fsx" != "$FSX_ID" ]]; then
    die "file system $FSX_ID is not backend '$BACKEND' (its file system is $fsx in $param)"
  fi
  return 0
}

# with_backend '<json>': the request, compact, with "backend": BACKEND added when a backend is chosen.
with_backend() { jq -c --arg b "$BACKEND" 'if $b == "" then . else . + {backend: $b} end' <<<"$1"; }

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
  meta="$(aws lambda invoke --function-name "$FN" --cli-binary-format raw-in-base64-out --output json \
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

# run_doc <instance> <document> '<parameters json>' -> waits and prints stdout. #283: returns 1 unless the command
# reached Success: also when send-command fails (inside $(...) errexit does not stop it) and when the wait runs out.
run_doc() {
  local iid="$1" doc="$2" params="$3" cid status="" i
  require_instance_id "$iid"
  cid="$(aws ssm send-command --instance-ids "$iid" --document-name "$doc" --parameters "$params" \
    --query Command.CommandId --output text)" || { log "ERROR: $doc: send-command to $iid failed"; return 1; }
  [[ -n "$cid" && "$cid" != None ]] || { log "ERROR: $doc: send-command to $iid returned no command id"; return 1; }
  for i in $(seq 1 "${RUN_DOC_POLLS:-180}"); do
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
    sleep "${RUN_DOC_SLEEP:-10}"
  done
  if [[ "$status" != Success ]]; then
    aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" \
      --query '[StandardOutputContent,StandardErrorContent]' --output text >&2 || true
    log "ERROR: $doc on $iid did not finish: still ${status:-Pending} after the wait (command $cid)"
    return 1
  fi
  aws ssm get-command-invocation --command-id "$cid" --instance-id "$iid" --query StandardOutputContent --output text
}

# epoch_iso <epoch seconds>: the UTC time as 2026-01-01T00:00:00Z (GNU date -d @..., BSD/macOS date -r ...)
epoch_iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || date -u -r "$1" +%Y-%m-%dT%H:%M:%SZ; }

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

# source_server_id <hostname> [instance-id]: the live (not disconnected) source server whose hostname hint has this
# short name (case-insensitive; an FQDN is cut at the first dot). #318: when several share it (other domains, or one
# added after onboarding), the instance id narrows them; without one, or still several, it fails and lists them,
# rather than picking one (a recovery or a launch-template change would hit the other server).
source_server_id() {
  local host servers matches n
  host="$(tr '[:upper:]' '[:lower:]' <<<"${1%%.*}")"
  servers="$(aws drs describe-source-servers --filters '{}' --output json)" || return 1
  matches="$(jq -c --arg h "$host" '
    [.items[] | select(((.sourceProperties.identificationHints.hostname // "") | ascii_downcase | split(".")[0]) == $h)
      | select(.dataReplicationInfo.dataReplicationState != "DISCONNECTED")
      | {id: .sourceServerID, instance: (.sourceProperties.identificationHints.awsInstanceID // ""),
         hostname: (.sourceProperties.identificationHints.hostname // "")}]' <<<"$servers")" || return 1
  n="$(jq length <<<"$matches")"
  if (( n > 1 )) && [[ -n "${2:-}" ]]; then
    matches="$(jq -c --arg i "$2" 'map(select(.instance == $i))' <<<"$matches")"
    n="$(jq length <<<"$matches")"
  fi
  if (( n > 1 )); then
    log "ERROR: $n live DRS source servers have the short name $host:" \
      "$(jq -r 'map("\(.id) (\(.hostname), \(.instance))") | join("; ")' <<<"$matches");" \
      "name the instance (DRS_FSXN_SRC) or set DRS_FSXN_SID"
    return 1
  fi
  jq -r '.[0].id // empty' <<<"$matches"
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
# #112: it also keeps the staging tag drs-fsxn:deployment=<name_prefix> (next to the server's own tags). DRS copies it
# onto its replication server, staging volumes and snapshots, so lab-down.sh finds them without the server's ID.
ensure_replication_settings() {
  local cur tags
  cur="$(aws drs get-replication-configuration --source-server-id "$1" --output json)"
  tags="$(jq -c --arg d "${FN%-orchestrator}" \
    '(.stagingAreaTags // {}) + (if $d == "" then {} else {"drs-fsxn:deployment": $d} end)' <<<"$cur")"
  if jq -e --arg s "$2" --argjson t "$tags" '.stagingAreaSubnetId == $s and .dataPlaneRouting == "PRIVATE_IP"
      and .createPublicIP == false and .autoReplicateNewDisks == false and (.stagingAreaTags // {}) == $t' \
      <<<"$cur" >/dev/null; then
    log "replication settings already set ($1: staging $2, private routing, new disks not replicated)"; return 0
  fi
  log "per-server replication settings: staging in the DR subnet, private routing, new disks not replicated," \
    "deployment staging tag ($1)"
  aws drs update-replication-configuration --source-server-id "$1" \
    --staging-area-subnet-id "$2" --data-plane-routing PRIVATE_IP --no-create-public-ip --no-auto-replicate-new-disks \
    --associate-default-security-group --replication-server-instance-type t3.medium \
    --default-large-staging-disk-type GP3 --staging-area-tags "$tags" --query '{staging:stagingAreaSubnetId,routing:dataPlaneRouting}' --output json
}
