data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account_id   = data.aws_caller_identity.current.account_id
  partition    = data.aws_partition.current.partition
  param_prefix = "/${var.name_prefix}"
  param_arn    = "arn:${local.partition}:ssm:${var.region}:${local.account_id}:parameter${local.param_prefix}"
}

# ------------------------------------------------------------ Lambda role
data "aws_iam_policy_document" "lambda_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.name_prefix}-orchestrator"
  assume_role_policy = data.aws_iam_policy_document.lambda_trust.json
}

resource "aws_iam_role_policy_attachment" "lambda_vpc" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "DrsRead"
    actions   = ["drs:DescribeRecoveryInstances", "drs:DescribeJobs", "drs:DescribeSourceServers"]
    resources = ["*"]
  }
  statement {
    sid       = "Ec2Read"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }
  statement {
    sid       = "Ec2DrModify"
    actions   = ["ec2:ModifyNetworkInterfaceAttribute", "ec2:CreateTags"]
    resources = ["*"]
  }
  statement {
    # Fencing stop is limited to instances tagged as protected by this solution.
    sid       = "Ec2FenceStop"
    actions   = ["ec2:StopInstances"]
    resources = ["arn:${local.partition}:ec2:${var.region}:${local.account_id}:instance/*"]
    condition {
      test     = "StringLike"
      variable = "aws:ResourceTag/drs-fsxn:host"
      values   = ["*"]
    }
  }
  statement {
    sid       = "HostRecords"
    actions   = ["ssm:GetParameter", "ssm:PutParameter"]
    resources = ["${local.param_arn}/host/*"]
  }
  statement {
    sid       = "DiskReportCleanup"
    actions   = ["ssm:DeleteParameter"]
    resources = ["${local.param_arn}/disks/*"]
  }
  statement {
    sid       = "OntapSecret"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.ontap.arn]
  }
  statement {
    sid       = "Alerts"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "orchestrator"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# ------------------------------------------------ SSM Automation role
data "aws_iam_policy_document" "automation_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ssm.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_iam_role" "automation" {
  name               = "${var.name_prefix}-automation"
  assume_role_policy = data.aws_iam_policy_document.automation_trust.json
}

data "aws_iam_policy_document" "automation" {
  statement {
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.orchestrator.arn]
  }
  statement {
    actions = ["ssm:SendCommand"]
    resources = [
      aws_ssm_document.guest_attach.arn,
      "arn:${local.partition}:ec2:${var.region}:${local.account_id}:instance/*",
    ]
  }
  statement {
    actions = [
      "ssm:DescribeInstanceInformation", "ssm:ListCommands", "ssm:ListCommandInvocations",
      "ssm:GetCommandInvocation", "ssm:DescribeAutomationExecutions",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "automation" {
  name   = "automation"
  role   = aws_iam_role.automation.id
  policy = data.aws_iam_policy_document.automation.json
}

# --------------------------------------------- instance profiles
data "aws_iam_policy_document" "ec2_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

# Guest Run Command output for the post-launch action is streamed to CloudWatch Logs by the instance.
data "aws_iam_policy_document" "guest_logs" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"]
    resources = ["${aws_cloudwatch_log_group.guest.arn}:*"]
  }
  statement {
    actions   = ["logs:DescribeLogGroups"]
    resources = ["*"]
  }
}

# Source server: SSM + DRS agent registration via instance profile.
resource "aws_iam_role" "source" {
  name               = "${var.name_prefix}-source"
  assume_role_policy = data.aws_iam_policy_document.ec2_trust.json
}

resource "aws_iam_role_policy_attachment" "source" {
  for_each = toset([
    "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore",
    "arn:${local.partition}:iam::aws:policy/service-role/AWSElasticDisasterRecoveryEc2InstancePolicy",
  ])
  role       = aws_iam_role.source.name
  policy_arn = each.value
}

# Status page disk report (display only). Not scoped per instance: SSM parameter names cannot carry the
# role-session instance ID through IAM policy variables, so any guest can overwrite any report.
data "aws_iam_policy_document" "disk_report" {
  statement {
    actions   = ["ssm:PutParameter"]
    resources = ["${local.param_arn}/disks/*"]
  }
}

resource "aws_iam_role_policy" "source_disk_report" {
  name   = "fsxn-dr-disk-report"
  role   = aws_iam_role.source.id
  policy = data.aws_iam_policy_document.disk_report.json
}

resource "aws_iam_role_policy" "recovery_disk_report" {
  name   = "fsxn-dr-disk-report"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.disk_report.json
}

resource "aws_iam_instance_profile" "source" {
  name = "${var.name_prefix}-source"
  role = aws_iam_role.source.name
}

# Recovery/drill instances launched by DRS (same profile for both; DRS has one launch template).
# They need no access to the host records or ONTAP: everything privileged runs in the Lambda.
resource "aws_iam_role" "recovery" {
  name               = "${var.name_prefix}-recovery"
  assume_role_policy = data.aws_iam_policy_document.ec2_trust.json
}

resource "aws_iam_role_policy_attachment" "recovery" {
  for_each = toset([
    "arn:${local.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore",
    "arn:${local.partition}:iam::aws:policy/service-role/AWSElasticDisasterRecoveryRecoveryInstancePolicy",
  ])
  role       = aws_iam_role.recovery.name
  policy_arn = each.value
}

# Lets the post-launch trigger (running on the launched instance) start the attach Automation for itself.
# The orchestrator re-derives drill/recovery from DRS for the given instance, so this grants no
# ability to turn a drill into a recovery.
data "aws_iam_policy_document" "recovery_trigger" {
  statement {
    actions = ["ssm:StartAutomationExecution"]
    # SSM authorizes the automation definition, the document and the new execution (L-27); all three must
    # be allowed, so the document ARNs still pin this to the attach Automation.
    resources = [
      "arn:${local.partition}:ssm:${var.region}:${local.account_id}:automation-definition/${aws_ssm_document.attach_luns.name}:*",
      "arn:${local.partition}:ssm:${var.region}:${local.account_id}:document/${aws_ssm_document.attach_luns.name}",
      "arn:${local.partition}:ssm:${var.region}:${local.account_id}:automation-execution/*",
    ]
  }
  statement {
    actions   = ["ssm:GetAutomationExecution"]
    resources = ["arn:${local.partition}:ssm:${var.region}:${local.account_id}:automation-execution/*"]
  }
  statement {
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.automation.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ssm.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "recovery_trigger" {
  name   = "fsxn-dr-post-launch-trigger"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.recovery_trigger.json
}

resource "aws_iam_role_policy" "recovery_logs" {
  name   = "fsxn-dr-guest-logs"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.guest_logs.json
}

resource "aws_iam_instance_profile" "recovery" {
  name = "${var.name_prefix}-recovery"
  role = aws_iam_role.recovery.name
}

# ------------------------------------------- DRS operator permissions
# Attach to whoever starts drills/recoveries: DRS sends the post-launch Command with the caller's
# credentials (G-26).
data "aws_iam_policy_document" "drs_operator" {
  statement {
    actions = ["ssm:SendCommand"]
    resources = [
      aws_ssm_document.post_launch_trigger.arn,
      "arn:${local.partition}:ec2:${var.region}:${local.account_id}:instance/*",
    ]
  }
}

resource "aws_iam_policy" "drs_operator" {
  name        = "${var.name_prefix}-drs-operator"
  description = "Extra permissions for identities that start DRS drills/recoveries with the FSxN post-launch action"
  policy      = data.aws_iam_policy_document.drs_operator.json
}
