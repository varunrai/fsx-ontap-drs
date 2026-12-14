#!/usr/bin/env bash
# Bring the lab up: terraform init + apply -> lab-bootstrap.sh for every lab source (in parallel) -> onboard.sh for
# the primary source (and the others with --onboard-all; otherwise their onboard command is printed).
# Resumable: terraform apply converges, lab-bootstrap.sh and onboard.sh read state first and
# change nothing that is already right, so rerun after any failure.
set -euo pipefail
usage() {
  cat <<USAGE
Usage: $0 [--yes] [--dry-run] [--onboard-all] [--boot-login] [--region <region>]
  --yes        pass -auto-approve to terraform apply (default: terraform asks for confirmation)
  --dry-run    print the planned stages; call no aws/terraform command
  --onboard-all  onboard every lab source (default: only the primary source; the others are prepared and their
               onboard command is printed, so the onboarding can be watched live on the status page)
  --boot-login onboard with --boot-login --verify-reboot (startup-task login, no saved logins; #153)
  --region     AWS region for the bootstrap/onboard stages (default: REGION, Terraform output, AWS_REGION)
Stages: terraform init, terraform apply, lab-bootstrap.sh --host <HOST> per source, onboard.sh (one volume per host, no
consistency group: ONTAP cannot lock snapshots on consistency-group members, #196).
Terraform dir: TF_DIR (default examples/lab). Stage scripts can be replaced with DRS_FSXN_LAB_BOOTSTRAP / DRS_FSXN_ONBOARD.
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
YES=false DRY=false ONBOARD_ALL=false BOOT_LOGIN=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --yes) YES=true; shift ;;
    --dry-run) DRY=true; shift ;;
    --onboard-all) ONBOARD_ALL=true; shift ;;
    --boot-login) BOOT_LOGIN=true; shift ;;
    --region) [[ $# -ge 2 && -n "$2" ]] || bad "--region needs a value"; REGION="$2"; shift 2 ;;
    *) bad "unknown argument '$1'" ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_BOOTSTRAP="${DRS_FSXN_LAB_BOOTSTRAP:-$HERE/lab-bootstrap.sh}"
ONBOARD="${DRS_FSXN_ONBOARD:-$HERE/onboard.sh}"
if $DRY; then
  echo "lab-up plan (Terraform dir: ${TF_DIR:-examples/lab})"
  echo "1) terraform init"
  echo "2) terraform apply$($YES && echo ' -auto-approve' || echo ' (asks for confirmation)')"
  echo "3) $LAB_BOOTSTRAP --host <HOST>, for every host in the Terraform output sources, in parallel"
  echo "   (a host on a second file system, Terraform output host_backends, is onboarded with --backend <its name>)"
  boot_login_flags="" other_sources="; the other sources are left prepared and their onboard command is printed"
  $BOOT_LOGIN && boot_login_flags=" --boot-login --verify-reboot"
  $ONBOARD_ALL && other_sources=" and every other source"
  echo "4) $ONBOARD --instance-id <instance-id> --hostname <HOST>" \
    "--iqn <iqn.1991-05.com.microsoft:host>$boot_login_flags"
  echo "   for the primary source$other_sources"
  echo "dry-run: nothing was called"
  exit 0
fi

EXPLICIT_REGION="${REGION:-}"
. "$HERE/common.sh"
echo "lab-up 1/4: terraform init"
terraform -chdir="$TF_DIR" init -input=false
echo "lab-up 2/4: terraform apply"
if $YES; then terraform -chdir="$TF_DIR" apply -auto-approve; else terraform -chdir="$TF_DIR" apply; fi
tf_out_reload   # the outputs common.sh read before the apply are stale now

# Resolve outputs only now: common.sh read them (region) before apply when sourced above.
REGION="${EXPLICIT_REGION:-$(tf_out region)}"; export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
PRIMARY="$(tf_out source_hostname)"
# hostname -> instance id; older lab state without the "sources" output has only the primary source
SOURCES="$(tf_out_json sources 2>/dev/null || true)"
jq -e 'type == "object" and length > 0' <<<"$SOURCES" >/dev/null 2>&1 \
  || SOURCES="$(jq -cn --arg h "$PRIMARY" --arg i "$(tf_out source_instance_id)" '{($h): $i}')"
mapfile -t HOSTS < <(jq -r 'keys[]' <<<"$SOURCES")

echo "lab-up 3/4: lab-bootstrap (${HOSTS[*]}, in parallel)"
PIDS=()
for h in "${HOSTS[@]}"; do
  "$LAB_BOOTSTRAP" --host "$h" > >(sed -u "s/^/[$h] /") 2>&1 &
  PIDS+=("$!")
done
bfail=""
for i in "${!PIDS[@]}"; do wait "${PIDS[$i]}" || bfail+=" ${HOSTS[$i]}"; done
if [[ -n "$bfail" ]]; then
  echo "lab-up: lab-bootstrap failed for:$bfail (nothing was onboarded; fix and rerun)" >&2
  exit 1
fi

echo "lab-up 4/4: onboard"
LATER=()
for h in "${HOSTS[@]}"; do
  iid="$(jq -r --arg h "$h" '.[$h]' <<<"$SOURCES")" lc="$(tr '[:upper:]' '[:lower:]' <<<"$h")"
  # the lab disks are D: (DATA) and E: (LOGS); SERVICES=a,b adds services to restart after the attach
  settings="$(jq -cn --arg s "${SERVICES:-}" \
    '{volumes: {DATA: "D", LOGS: "E"}} + (if $s == "" then {} else {services: ($s | split(","))} end)')"
  # #180: the lab ladder takes a snapshot every 5 minutes, each locked 1 hour (within the lab's lock_max_hours = 3),
  # so a lab-down never waits long for a lock.
  args=(--instance-id "$iid" --hostname "$h" --iqn "iqn.1991-05.com.microsoft:$lc"
    --region "$REGION" --settings "$settings" --ladder "${LAB_LADDER:-5min:12:1}")
  $BOOT_LOGIN && args+=(--boot-login --verify-reboot)
  # #125: every source is onboarded on its file system by registry name (one orchestrator; the Terraform outputs
  # give its function and the deployment prefix)
  hb="$(host_backend "$h")"
  if [[ -n "$hb" ]]; then
    args+=(--backend "$(jq -r '.backend' <<<"$hb")"
      --fsx-id "$(jq -r '.fsx_file_system_id' <<<"$hb")" --post-launch-doc "$(jq -r '.post_launch_document' <<<"$hb")"
      --isolated-sg-id "$(jq -r '.isolated_security_group_id' <<<"$hb")"
      --instance-profile "$(jq -r '.recovery_instance_profile' <<<"$hb")")
    $BOOT_LOGIN && args+=(--boot-login-doc "$(jq -r '.source_boot_login_document' <<<"$hb")")
  fi
  if [[ "$h" == "$PRIMARY" ]] || $ONBOARD_ALL; then
    echo "lab-up: onboard $iid ($h)"
    "$ONBOARD" "${args[@]}"
  else
    LATER+=("TF_DIR=$TF_DIR scripts/onboard.sh $(printf '%q ' "${args[@]}")")
  fi
done
if ((${#LATER[@]})); then
  echo "lab-up: prepared but not onboarded (watch it live on the status page, tab #readiness):"
  printf '  %s\n' "${LATER[@]}"
fi
echo "lab-up: done"
