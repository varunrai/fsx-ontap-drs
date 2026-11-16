#!/usr/bin/env bash
# Bring the lab up: terraform init + apply -> lab-bootstrap.sh -> onboard.sh for the lab source.
# Resumable: terraform apply converges, lab-bootstrap.sh and onboard.sh read state first and
# change nothing that is already right, so rerun after any failure.
set -euo pipefail
usage() {
  cat <<USAGE
Usage: $0 [--yes] [--dry-run] [--region <region>]
  --yes        pass -auto-approve to terraform apply (default: terraform asks for confirmation)
  --dry-run    print the planned stages; call no aws/terraform command
  --region     AWS region for the bootstrap/onboard stages (default: REGION, Terraform output, AWS_REGION)
Stages: terraform init, terraform apply, lab-bootstrap.sh, onboard.sh --cg cg_app01.
Terraform dir: TF_DIR (default examples/lab). Stage scripts can be replaced with DRS_FSXN_LAB_BOOTSTRAP / DRS_FSXN_ONBOARD.
USAGE
}
bad() { echo "$(basename "$0"): $*" >&2; usage >&2; exit 2; }
YES=false DRY=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --yes) YES=true; shift ;;
    --dry-run) DRY=true; shift ;;
    --region) [[ $# -ge 2 && -n "$2" ]] || bad "--region needs a value"; REGION="$2"; shift 2 ;;
    *) bad "unknown argument '$1'" ;;
  esac
done

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LAB_BOOTSTRAP="${DRS_FSXN_LAB_BOOTSTRAP:-$HERE/lab-bootstrap.sh}"
ONBOARD="${DRS_FSXN_ONBOARD:-$HERE/onboard.sh}"
CG=cg_app01
if $DRY; then
  echo "lab-up plan (Terraform dir: ${TF_DIR:-examples/lab})"
  echo "1) terraform init"
  echo "2) terraform apply$($YES && echo ' -auto-approve' || echo ' (asks for confirmation)')"
  echo "3) $LAB_BOOTSTRAP"
  echo "4) $ONBOARD --instance-id <source_instance_id> --hostname <source_hostname> --iqn <iqn.1991-05.com.microsoft:hostname> --cg $CG"
  echo "dry-run: nothing was called"
  exit 0
fi

EXPLICIT_REGION="${REGION:-}"
. "$HERE/common.sh"
echo "lab-up 1/4: terraform init"
terraform -chdir="$TF_DIR" init -input=false
echo "lab-up 2/4: terraform apply"
if $YES; then terraform -chdir="$TF_DIR" apply -auto-approve; else terraform -chdir="$TF_DIR" apply; fi

# Resolve outputs only now: common.sh read them (region) before apply when sourced above.
REGION="${EXPLICIT_REGION:-$(tf_out region)}"; export AWS_REGION="$REGION" AWS_DEFAULT_REGION="$REGION"
SRC="$(tf_out source_instance_id)"
HOST="$(tf_out source_hostname)"
IQN="iqn.1991-05.com.microsoft:$(tr '[:upper:]' '[:lower:]' <<<"$HOST")"   # same convention as lab-bootstrap.sh

echo "lab-up 3/4: lab-bootstrap"
"$LAB_BOOTSTRAP"
echo "lab-up 4/4: onboard $SRC ($HOST)"
"$ONBOARD" --instance-id "$SRC" --hostname "$HOST" --iqn "$IQN" --cg "$CG" --region "$REGION"
echo "lab-up: done"
