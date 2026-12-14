# shellcheck shell=bash
# Name rules shared by the scripts, with no side effects: sourced before argument checks, ahead of common.sh (which
# reads Terraform outputs and the AWS region as soon as it is sourced). common.sh sources it too.

# valid_backend_name <name>: a backend registry name (^[a-z0-9][a-z0-9_-]{0,31}$, as the module and Lambda check).
valid_backend_name() { [[ "${1:-}" =~ ^[a-z0-9][a-z0-9_-]{0,31}$ ]]; }

# host_key <hostname>: the host record key: the short name (no domain), upper case.
host_key() { local h="${1%%.*}"; printf '%s' "${h^^}"; }
