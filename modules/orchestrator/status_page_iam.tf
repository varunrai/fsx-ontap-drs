# Hosted status page Lambda role: READ-ONLY. scripts/tests/test_status_page_iam.sh guards the action
# list below (no Put/Create/Delete/Modify/Update/Start/Stop/Terminate/Send/Attach, no lambda:Invoke*,
# no iam:, no wildcard actions). Keep the status page unable to change anything.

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
}

data "aws_iam_policy_document" "status" {
  count = var.enable_status_page ? 1 : 0

  statement {
    sid       = "DrsRead"
    actions   = ["drs:DescribeSourceServers", "drs:DescribeRecoveryInstances", "drs:DescribeJobs"]
    resources = ["*"]
  }
  statement {
    # Host records (<prefix>/host) and disk reports (<prefix>/disks), read recursively.
    sid       = "HostAndDiskRecordsRead"
    actions   = ["ssm:GetParametersByPath"]
    resources = [local.param_arn, "${local.param_arn}/*"]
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
    # Readiness checks: DRS launch settings and the launch template's default version, per source server.
    sid       = "LaunchSettingsRead"
    actions   = ["drs:GetLaunchConfiguration", "drs:ListLaunchActions", "ec2:DescribeLaunchTemplateVersions"]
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
    resources = [var.status_ontap_secret_arn]
  }
}

resource "aws_iam_role_policy" "status" {
  count  = var.enable_status_page ? 1 : 0
  name   = "status-page"
  role   = aws_iam_role.status[0].id
  policy = data.aws_iam_policy_document.status[0].json
}
