# Hosted status page Lambda role: READ-ONLY. scripts/tests/test_status_page_iam.sh guards the action
# list below (no Put/Create/Delete/Modify/Update/Start/Stop/Terminate/Send/Attach, no lambda:Invoke* (the hosted
# page reads other file systems' ONTAP directly, it never invokes an orchestrator),
# no iam:, no wildcard actions). Keep the status page unable to change anything.

locals {
  # #125: the read-only ONTAP secret of every file system (the single form: status_ontap_secret_arn). Never the
  # orchestrator's admin secrets. scripts/tests/test_status_page_iam.sh pins this expression.
  status_ontap_secret_arns = distinct([for k in local.backend_keys : local.backends[k].status_ontap_secret_arn])
}

resource "aws_iam_role" "status" {
  count              = var.enable_status_page ? 1 : 0
  name               = "${var.name_prefix}-status"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
  tags               = local.tags
}

# VPC networking and CloudWatch Logs for the Lambda itself.
resource "aws_iam_role_policy_attachment" "status_vpc" {
  count      = var.enable_status_page ? 1 : 0
  role       = aws_iam_role.status[0].name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
  # destroy order: the allow is detached before the policy that denies log group creation is removed
  depends_on = [aws_iam_role_policy.status]
}

data "aws_iam_policy_document" "status" {
  count = var.enable_status_page ? 1 : 0

  statement {
    # Terraform owns the function's log group. The managed VPC policy would let a late log delivery during destroy
    # create it again, outside Terraform.
    sid       = "NoLogGroupCreate"
    effect    = "Deny"
    actions   = ["logs:CreateLogGroup"]
    resources = ["*"]
  }
  statement {
    sid       = "DrsRead"
    actions   = ["drs:DescribeSourceServers", "drs:DescribeRecoveryInstances", "drs:DescribeJobs"]
    resources = ["*"]
  }
  statement {
    # Host records (<prefix>/host) and disk reports (<prefix>/disks), read recursively.
    sid       = "HostAndDiskRecordsRead"
    actions   = ["ssm:GetParametersByPath"]
    resources = flatten([for a in local.param_arns : [a, "${a}/*"]]) # #125: every file system's prefix
  }
  statement {
    # Other file systems' deployments: host records, disk reports and onboarding progress under the discovery prefix.
    sid       = "DiscoveredRecordsRead"
    actions   = ["ssm:GetParametersByPath"]
    resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter/${var.status_discovery_name_prefix}*"]
  }
  statement {
    # Lists the orchestrator Lambda functions by tag (tag metadata only; cannot be resource-scoped).
    sid       = "TagDiscovery"
    actions   = ["tag:GetResources"]
    resources = ["*"]
  }
  statement {
    sid       = "AutomationRead"
    actions   = ["ssm:DescribeAutomationExecutions", "ssm:GetAutomationExecution"]
    resources = ["*"]
  }
  statement {
    sid       = "Ec2Read"
    actions   = ["ec2:DescribeInstances", "ec2:DescribeVolumes", "ec2:DescribeSubnets"]
    resources = ["*"]
  }
  statement {
    # Readiness checks: DRS launch and replication settings (is auto-replication of new disks off?) and the launch template's default
    # version, per source server.
    sid       = "LaunchSettingsRead"
    actions   = ["drs:GetLaunchConfiguration", "drs:GetReplicationConfiguration", "drs:ListLaunchActions", "ec2:DescribeLaunchTemplateVersions"]
    resources = ["*"]
  }

  statement {
    sid       = "FsxRead"
    actions   = ["fsx:DescribeFileSystems"]
    resources = ["*"]
  }
  statement {
    sid       = "MetricsRead"
    actions   = ["cloudwatch:GetMetricData"]
    resources = ["*"]
  }
  statement {
    # The read-only ONTAP credentials; also the source of the page's redaction key.
    sid       = "StatusOntapSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = concat(local.status_ontap_secret_arns, var.status_discovery_secret_arns)
  }
  dynamic "statement" {
    # #315: the read-only secrets may be on a customer managed key too
    for_each = length(var.secret_kms_key_arns) > 0 ? [1] : []
    content {
      sid       = "StatusOntapSecretKey"
      actions   = ["kms:Decrypt"]
      resources = var.secret_kms_key_arns
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["secretsmanager.${local.region}.amazonaws.com"]
      }
    }
  }
}

resource "aws_iam_role_policy" "status" {
  count  = var.enable_status_page ? 1 : 0
  name   = "status-page"
  role   = aws_iam_role.status[0].id
  policy = data.aws_iam_policy_document.status[0].json
}
