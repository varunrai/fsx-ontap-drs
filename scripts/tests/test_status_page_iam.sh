#!/usr/bin/env bash
# Guard: the hosted status page Lambda role must stay read-only.
# Lints modules/orchestrator/status_page_iam.tf: action strings (values under literal `actions = [...]`), the
# managed-policy attachment and the IAM resource types used. Resources (ARNs) are not inspected: Describe-style
# actions need "*". Anything the lint cannot read as a literal action list (jsonencode, heredocs, inline_policy,
# managed_policy_arns, capital Action, non-literal `actions =`) fails, so it cannot be used to hide an action.
# Usage: test_status_page_iam.sh [path-to-status_page_iam.tf]   (or env STATUS_IAM_FILE)
# With a path the lint runs on that file only; without one it lints the real file, then runs the self-test
# section that proves the lint rejects each known evasion and bad action.
set -f  # no globbing of "*" actions
HERE="$(cd "$(dirname "$0")" && pwd)"
REAL="$HERE/../../modules/orchestrator/status_page_iam.tf"
F="${1:-${STATUS_IAM_FILE:-}}"
fail=0

# lint FILE: prints PASS/FAIL lines; returns 1 if any FAIL.
lint() {
  local f="$1" rc=0
  ok() { echo "PASS $1"; }; bad() { echo "FAIL $1"; rc=1; }

  if [ ! -f "$f" ]; then echo "FAIL status_page_iam.tf is missing ($f)"; return 1; fi

  # Non-comment lines only.
  local BODY; BODY="$(grep -v '^[[:space:]]*#' "$f")"

  # Constructs that can carry actions the literal extraction below would not see.
  local pat desc
  for pat in 'jsonencode' '<<' 'inline_policy' 'managed_policy_arns' '(^|[^A-Za-z_])(Not)?Action([^A-Za-z_]|$)' 'not_actions'; do
    if printf '%s\n' "$BODY" | grep -Eq "$pat"; then bad "forbidden construct /$pat/ (actions must be literal lists)"; fi
  done

  # Every `actions =` must be followed by a literal list.
  local nonlit
  nonlit="$(printf '%s\n' "$BODY" | grep -E '(^|[^_A-Za-z])actions[[:space:]]*=' | grep -Ev 'actions[[:space:]]*=[[:space:]]*\[')"
  [ -z "$nonlit" ] && ok "every actions = is a literal list" || bad "non-literal actions: $nonlit"

  # Every quoted string inside an `actions = [ ... ]` block (multi-line blocks included).
  local ACTIONS
  ACTIONS="$(printf '%s\n' "$BODY" | awk '
    /(^|[^_a-z])actions[[:space:]]*=/ { on = 1 }
    on { print }
    on && /\]/ { on = 0 }
  ' | grep -o '"[^"]*"' | tr -d '"' | grep -v '^actions$')"

  [ -n "$ACTIONS" ] && ok "found $(printf '%s\n' "$ACTIONS" | wc -l) action strings" || bad "no actions found"

  local hits
  check_deny() { # description regex
    hits="$(printf '%s\n' "$ACTIONS" | grep -E "$2")"
    if [ -n "$hits" ]; then bad "$1: $(printf '%s ' $hits)"; else ok "no $1"; fi
  }
  check_deny "wildcard action"           '^\*$|:\*$|\*'
  check_deny "lambda:Invoke action"      '^lambda:Invoke'
  check_deny "iam: action"               '^iam:'
  check_deny "sts: action"               '^sts:'
  check_deny "write/mutating action"     ':(Put|Create|Delete|Modify|Update|Start|Stop|Terminate|Send|Attach)'

  # Default deny: anything outside this allowlist also fails, so a new verb cannot slip past the denylist.
  local ALLOWED='^(drs:DescribeSourceServers|drs:DescribeRecoveryInstances|drs:DescribeJobs|ssm:GetParametersByPath|ssm:DescribeAutomationExecutions|ssm:GetAutomationExecution|ec2:DescribeInstances|ec2:DescribeVolumes|ec2:DescribeSubnets|fsx:DescribeFileSystems|cloudwatch:GetMetricData|secretsmanager:GetSecretValue)$'
  local extra; extra="$(printf '%s\n' "$ACTIONS" | grep -Ev "$ALLOWED")"
  [ -z "$extra" ] && ok "every action is on the read-only allowlist" || bad "actions outside the allowlist: $(printf '%s ' $extra)"

  # Managed policies: only the VPC access execution role.
  local POLICIES; POLICIES="$(printf '%s\n' "$BODY" | grep -o 'policy_arn[[:space:]]*=.*')"
  if [ -n "$POLICIES" ] && printf '%s\n' "$POLICIES" | grep -q 'service-role/AWSLambdaVPCAccessExecutionRole'; then
    ok "AWSLambdaVPCAccessExecutionRole attached"; else bad "AWSLambdaVPCAccessExecutionRole attachment missing"; fi
  local others; others="$(printf '%s\n' "$POLICIES" | grep -v 'service-role/AWSLambdaVPCAccessExecutionRole')"
  [ -z "$others" ] && ok "no other managed policy" || bad "unexpected managed policy: $others"
  printf '%s\n' "$BODY" | grep -Eq 'resource "aws_iam_role_policy_attachment"' || bad "no policy attachment resource"

  # Only the IAM resource types this file legitimately uses.
  local types; types="$(printf '%s\n' "$BODY" | sed -n 's/^[[:space:]]*resource[[:space:]]*"\(aws_iam_[a-z_]*\)".*/\1/p' | sort -u)"
  local t badt=""
  for t in $types; do
    case "$t" in aws_iam_role|aws_iam_role_policy|aws_iam_role_policy_attachment) ;; *) badt="$badt $t";; esac
  done
  [ -z "$badt" ] && ok "only allowed aws_iam_* resource types" || bad "unexpected IAM resource types:$badt"
  local dt; dt="$(printf '%s\n' "$BODY" | sed -n 's/^[[:space:]]*data[[:space:]]*"\(aws_iam_[a-z_]*\)".*/\1/p' | sort -u | grep -v '^aws_iam_policy_document$')"
  [ -z "$dt" ] && ok "only aws_iam_policy_document data sources" || bad "unexpected IAM data sources: $(printf '%s ' $dt)"

  # No other file in the module may attach policies to the status role.
  local dir other; dir="$(dirname "$f")"
  while IFS= read -r other; do  # (globbing is off: set -f)
    [ "$(basename "$other")" = "$(basename "$f")" ] && continue
    if awk '
      /^resource[[:space:]]+"/ { split($0, a, "\""); cur = a[2] }
      /^}/ { cur = "" }
      cur ~ /^aws_iam_(role_policy|role_policy_attachment|policy_attachment|role_policies_exclusive|role_policy_attachments_exclusive)$/ && /aws_iam_role\.status/ { found = 1 }
      END { exit !found }' "$other"; then
      bad "$(basename "$other") attaches a policy to aws_iam_role.status"
    fi
  done < <(find "$dir" -maxdepth 1 -name '*.tf' -type f | sort)
  [ "$rc" -eq 0 ] && echo "PASS status page IAM is read-only"
  return $rc
}

if [ -n "$F" ]; then
  lint "$F"; exit $?
fi

lint "$REAL"; fail=$?

# ------------------------------------------------------------------ self-test
# Each mutation of the real file must make the lint fail; the unmodified copy must pass.
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
selftest_fail() { echo "FAIL selftest: $1 was NOT rejected"; fail=1; }
selftest_ok()   { echo "PASS selftest: $1 rejected"; }
mutant() { # name  append-text  [sed-expr]
  local d="$T/$1"; mkdir -p "$d"
  if [ -n "${3:-}" ]; then sed "$3" "$REAL" > "$d/status_page_iam.tf"; else cp "$REAL" "$d/status_page_iam.tf"; fi
  [ -n "$2" ] && printf '\n%s\n' "$2" >> "$d/status_page_iam.tf"
  if lint "$d/status_page_iam.tf" >/dev/null; then selftest_fail "$1"; else selftest_ok "$1"; fi
}
# control: an unmodified copy passes
mkdir -p "$T/control"; cp "$REAL" "$T/control/status_page_iam.tf"
lint "$T/control/status_page_iam.tf" >/dev/null && echo "PASS selftest: unmodified copy accepted" || { echo "FAIL selftest: unmodified copy rejected"; fail=1; }

A='"fsx:DescribeFileSystems"'
inj() { echo "s/$A/$A, $1/"; }  # inject one more literal action next to the fsx one
mutant "action sts:AssumeRole"          "" "$(inj '"sts:AssumeRole"')"
mutant "action ssm:StartAutomationExecution" "" "$(inj '"ssm:StartAutomationExecution"')"
mutant "action lambda:InvokeFunction"   "" "$(inj '"lambda:InvokeFunction"')"
mutant "action iam:PassRole"            "" "$(inj '"iam:PassRole"')"
mutant "action ec2:*"                   "" "$(inj '"ec2:*"')"
mutant 'action *'                       "" "$(inj '"*"')"
mutant "jsonencode policy" 'resource "aws_iam_role_policy" "x" {
  name   = "x"
  role   = aws_iam_role.status[0].id
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "ec2:RunInstances", Resource = "*" }] })
}'
mutant "heredoc policy" 'resource "aws_iam_role_policy" "x" {
  name   = "x"
  role   = aws_iam_role.status[0].id
  policy = <<EOP
{"Statement":[{"Effect":"Allow","Action":"s3:*","Resource":"*"}]}
EOP
}'
mutant "capital Action"    'locals { p = "x" }
# below is not a comment-only line
x = { Action = "iam:*" }'
mutant "NotAction"         'x = { NotAction = "iam:*" }'
mutant "not_actions"       'data "aws_iam_policy_document" "y" { statement { not_actions = ["iam:*"] resources = ["*"] } }'
mutant "actions = local.x" 'data "aws_iam_policy_document" "y" {
  statement {
    actions   = local.x
    resources = ["*"]
  }
}'
mutant "actions = var.x"   'data "aws_iam_policy_document" "y" {
  statement {
    actions   = var.x
    resources = ["*"]
  }
}'
mutant "inline_policy"     'resource "aws_iam_role" "z" {
  inline_policy {
    name = "p"
  }
}'
mutant "managed_policy_arns" 'resource "aws_iam_role" "z" {
  managed_policy_arns = ["arn:aws:iam::aws:policy/AdministratorAccess"]
}'
mutant "extra managed policy" 'resource "aws_iam_role_policy_attachment" "admin" {
  role       = aws_iam_role.status[0].name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}'
mutant "unexpected aws_iam resource type" 'resource "aws_iam_user_policy" "u" {
  name = "u"
}'
mutant "unexpected aws_iam_policy_attachment" 'resource "aws_iam_policy_attachment" "pa" {
  name = "pa"
}'
mutant "unexpected aws_iam data source" 'data "aws_iam_role" "r" {
  name = "r"
}'
mutant "attachment removed" "" '/policy_arn/d'

# Cross-file: another .tf in the module attaches a policy to the status role.
d="$T/crossfile"; mkdir -p "$d"; cp "$REAL" "$d/status_page_iam.tf"
cat > "$d/other.tf" <<'EOT'
resource "aws_iam_role_policy" "sneaky" {
  name   = "sneaky"
  role   = aws_iam_role.status[0].id
  policy = data.aws_iam_policy_document.whatever.json
}
EOT
lint "$d/status_page_iam.tf" >/dev/null && selftest_fail "policy attached from another file" || selftest_ok "policy attached from another file"
# ...and the module's real other files must not trip it (lint of the real file already covers this).

[ "$fail" -eq 0 ] && echo "PASS all status page IAM guard checks"
exit $fail
