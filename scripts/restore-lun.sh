#!/usr/bin/env bash
# restore-lun.sh: restore a protected host's LUNs in place from a snapshot (#180). Operator-started only.
#   plan (the Lambda checks everything and changes nothing) -> --yes -> keep the current state as an unlocked
#   pre_restore_<epoch> snapshot -> single-file SnapRestore of each LUN. Starting the host is left to you.
usage() {
  cat <<'EOF'
Usage: restore-lun.sh --hostname HOST [--snapshot NAME] [--allow-after-anomaly] [--dry-run | --yes]

Restores every LUN of HOST in place from NAME (default: the host record's lastVerifiedGood snapshot).
The Lambda action restore_luns refuses unless the host's instance is stopped, the snapshot is on every volume
(for several volumes: taken by the consistency group) and no other machine is logged in as the host's IQN.
While the host has an anomaly recorded, the snapshot must be older than it: the default is then the newest
verified point from before the anomaly, and a named snapshot from the anomaly on is refused.
Before restoring it keeps the current (damaged) state as an unlocked snapshot pre_restore_<epoch>.

  --hostname HOST      Windows computer name (short or FQDN)
  --snapshot NAME      snapshot to restore from (default: lastVerifiedGood)
  --allow-after-anomaly
                       restore NAME (or lastVerifiedGood) even if it is not older than the host's anomaly;
                       only after checking that it does not hold the damage
  --dry-run            show the plan, change nothing (wins over --yes)
  --yes                restore (without it the script changes nothing and exits 2)
  --function-name F    orchestrator Lambda (default: Terraform output orchestrator_function)
  --region R           AWS Region (default: Terraform output region)

This script never starts or stops the instance. Stop it first; start it when the restore is done.
Terraform outputs are read from TF_DIR (default examples/lab; existing servers: TF_DIR=examples/existing).
EOF
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
[[ $# -gt 0 ]] || { usage >&2; exit 2; }

HOST="" SNAP="" DRY=false YES=false AFTER=false O_FN=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --dry-run) DRY=true; shift; continue ;;
    --yes) YES=true; shift; continue ;;
    --allow-after-anomaly) AFTER=true; shift; continue ;;
    --hostname|--snapshot|--function-name|--region) [[ $# -ge 2 && -n "$2" ]] || bad "$1 needs a value" ;;
    *) bad "unknown argument '$1'" ;;
  esac
  case "$1" in
    --hostname) HOST="$2" ;; --snapshot) SNAP="$2" ;; --function-name) O_FN="$2" ;; --region) REGION="$2" ;;
  esac
  shift 2
done

# Validate before any AWS call. Values reach the payload only through jq --arg.
[[ -n "$HOST" ]] || bad "--hostname is required"
[[ "$HOST" =~ ^[A-Za-z0-9-]{1,15}(\.[A-Za-z0-9-]+)*$ ]] || bad "invalid hostname '$HOST'"
[[ -z "$SNAP" || "$SNAP" =~ ^[A-Za-z0-9_.:-]{1,255}$ ]] || bad "invalid snapshot name '$SNAP'"
$DRY || $YES || bad "pass --dry-run to see the plan, or --yes to restore"
. "$(dirname "$0")/names.sh"
HOST_KEY="$(host_key "$HOST")"
[[ -n "$O_FN" ]] && export DRS_FSXN_FN="$O_FN"
export DRS_FSXN_HOST="$HOST_KEY"

. "$(dirname "$0")/common.sh"
require_region
[[ -n "$FN" ]] || die "no orchestrator Lambda: pass --function-name or set TF_DIR to a deployed example"

payload() { # payload <dryRun true|false>
  jq -cn --arg h "$HOST_KEY" --arg s "$SNAP" --argjson d "$1" --argjson a "$AFTER" \
    '{action: "restore_luns", hostname: $h, confirmHostname: $h, dryRun: $d}
     + (if $s == "" then {} else {snapshot: $s} end) + (if $a then {allowAfterAnomaly: true} else {} end)'
}

plan="$(invoke_lambda "$(payload true)")"
echo "Restore plan for $HOST_KEY (instance $(jq -r '.instanceId // "?"' <<<"$plan")):"
echo "  from snapshot: $(jq -r '.snapshot' <<<"$plan")"
jq -r '.luns[] | "  LUN: " + .' <<<"$plan"
echo "  LUNs not listed here (for example one that was deleted and is no longer mapped) are not restored:"
echo "  compare with the host's disks; the lab guide shows how to restore a deleted LUN."
if $DRY; then
  echo "Dry run: nothing was changed. Rerun with --yes (and without --dry-run) to restore."
  exit 0
fi

log "restoring $HOST_KEY (the current state is kept first)"
res="$(invoke_lambda "$(payload false)")"
echo "Kept the state before the restore as: $(jq -r '.preRestoreSnapshot' <<<"$res")" \
  "(unlocked; delete it when no longer needed)"
echo "Restored $(jq -r '.luns | length' <<<"$res") LUN(s) from $(jq -r '.snapshot' <<<"$res")" \
  "in $(jq -r '.seconds' <<<"$res") s."
echo "Start the instance when ready:" \
  "aws ec2 start-instances --instance-ids $(jq -r '.instanceId // "<instance-id>"' <<<"$res")"
