#!/usr/bin/env bash
# Guard: the hosted status page Lambda role must stay read-only.
# Inspects only the action strings (values under `actions = [...]`) and the managed-policy attachment in
# modules/orchestrator/status_page_iam.tf; resources are not checked (Describe-style actions need "*").
# Usage: test_status_page_iam.sh [path-to-status_page_iam.tf]
HERE="$(cd "$(dirname "$0")" && pwd)"
set -f  # no globbing of "*" actions
F="${1:-$HERE/../../modules/orchestrator/status_page_iam.tf}"
fail=0
ok() { echo "PASS $1"; }; bad() { echo "FAIL $1"; fail=1; }

if [ ! -f "$F" ]; then
  echo "FAIL status_page_iam.tf is missing ($F)"
  exit 1
fi

# Non-comment lines only.
BODY="$(grep -v '^[[:space:]]*#' "$F")"

# Every quoted string inside an `actions = [ ... ]` block (multi-line blocks included).
ACTIONS="$(printf '%s\n' "$BODY" | awk '
  /(^|[^_a-z])actions[[:space:]]*=/ { on = 1 }
  on { print }
  on && /\]/ { on = 0 }
' | grep -o '"[^"]*"' | tr -d '"' | grep -v '^actions$')"

[ -n "$ACTIONS" ] && ok "found $(printf '%s\n' "$ACTIONS" | wc -l) action strings" || bad "no actions found"

printf '%s\n' "$BODY" | grep -q 'not_actions' && bad "not_actions is not allowed" || ok "no not_actions"

check_deny() { # description regex
  hits="$(printf '%s\n' "$ACTIONS" | grep -E "$2")"
  if [ -n "$hits" ]; then bad "$1: $(printf "%s " $hits)"; else ok "no $1"; fi
}
check_deny "wildcard action"           '^\*$|:\*$|\*'
check_deny "lambda:Invoke action"      '^lambda:Invoke'
check_deny "iam: action"               '^iam:'
check_deny "write/mutating action"     ':(Put|Create|Delete|Modify|Update|Start|Stop|Terminate|Send|Attach)'

# Default deny: anything outside this allowlist also fails, so a new verb cannot slip past the denylist.
ALLOWED='^(sts:AssumeRole|drs:DescribeSourceServers|drs:DescribeRecoveryInstances|drs:DescribeJobs|ssm:GetParametersByPath|ssm:DescribeAutomationExecutions|ssm:GetAutomationExecution|ec2:DescribeInstances|ec2:DescribeVolumes|ec2:DescribeSubnets|fsx:DescribeFileSystems|cloudwatch:GetMetricData|secretsmanager:GetSecretValue)$'
extra="$(printf '%s\n' "$ACTIONS" | grep -Ev "$ALLOWED")"
[ -z "$extra" ] && ok "every action is on the read-only allowlist" || bad "actions outside the allowlist: $(printf "%s " $extra)"

# Managed policies: only the VPC access execution role.
POLICIES="$(printf '%s\n' "$BODY" | grep -o 'policy_arn[[:space:]]*=.*' )"
[ -n "$POLICIES" ] && printf '%s\n' "$POLICIES" | grep -q 'service-role/AWSLambdaVPCAccessExecutionRole' \
  && ok "AWSLambdaVPCAccessExecutionRole attached" || bad "AWSLambdaVPCAccessExecutionRole attachment missing"
others="$(printf '%s\n' "$POLICIES" | grep -v 'service-role/AWSLambdaVPCAccessExecutionRole')"
[ -z "$others" ] && ok "no other managed policy" || bad "unexpected managed policy: $others"
printf '%s\n' "$BODY" | grep -Eq 'aws_iam_role_policy_attachment|aws_iam_policy_attachment' || bad "no policy attachment resource"

if [ "$fail" -eq 0 ]; then echo "PASS status page IAM is read-only"; fi
exit $fail
