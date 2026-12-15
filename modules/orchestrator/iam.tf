data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region
  param_arn  = "arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter${local.param_prefix}"
  # #125: one ARN prefix per file system's SSM prefix (the single form: just param_arn)
  param_arns = [for k in local.backend_keys : "arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter${local.backends[k].param_prefix}"]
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
  tags               = local.tags
}

resource "aws_iam_role_policy_attachment" "lambda_vpc" {
  role       = aws_iam_role.lambda.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
  # destroy order: the allow is detached before the policy that denies log group creation is removed
  depends_on = [aws_iam_role_policy.lambda]
}

data "aws_iam_policy_document" "lambda" {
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
    actions   = ["drs:DescribeRecoveryInstances", "drs:DescribeJobs", "drs:DescribeSourceServers"]
    resources = ["*"]
  }
  statement {
    sid       = "Ec2Read"
    actions   = ["ec2:DescribeInstances"]
    resources = ["*"]
  }
  statement {
    # Tags are limited to the keys the Lambda writes, and to instances DRS manages (a live drill
    # instance carries AWSElasticDisasterRecoveryManaged=drs.amazonaws.com when the Lambda tags it).
    sid       = "Ec2DrTag"
    actions   = ["ec2:CreateTags"]
    resources = ["arn:${local.partition}:ec2:${local.region}:${local.account_id}:instance/*"]
    condition {
      test     = "StringEquals"
      variable = "aws:ResourceTag/AWSElasticDisasterRecoveryManaged"
      values   = ["drs.amazonaws.com"]
    }
    condition {
      test     = "ForAllValues:StringEquals"
      variable = "aws:TagKeys"
      values   = ["drs-fsxn:mode", "drs-fsxn:host"]
    }
  }
  statement {
    # Not limited by tag: the DRS-applied tag on recovery instances is unverified, and EC2 evaluates
    # ModifyNetworkInterfaceAttribute against the network interface, which carries no such tag.
    # Only code (B-22) keeps this to DRS recovery instances; IAM does not.
    sid       = "Ec2DrIsolate"
    actions   = ["ec2:ModifyNetworkInterfaceAttribute"]
    resources = ["*"]
  }
  statement {
    # Fencing stop is limited to instances tagged as protected by this solution.
    sid       = "Ec2FenceStop"
    actions   = ["ec2:StopInstances"]
    resources = ["arn:${local.partition}:ec2:${local.region}:${local.account_id}:instance/*"]
    condition {
      test     = "StringLike"
      variable = "aws:ResourceTag/drs-fsxn:host"
      values   = ["*"]
    }
  }
  statement {
    sid       = "HostRecords"
    actions   = ["ssm:GetParameter", "ssm:PutParameter"]
    resources = [for a in local.param_arns : "${a}/host/*"]
  }
  statement {
    # #180: the drill sweep reads every host record to check its verified-good restore point.
    sid       = "HostRecordsList"
    actions   = ["ssm:GetParametersByPath"]
    resources = [for a in local.param_arns : "${a}/host"]
  }
  statement {
    # #180: ladder_check keeps the last snapshot-space sample per volume.
    sid       = "LadderSamples"
    actions   = ["ssm:GetParameter", "ssm:PutParameter"]
    resources = [for a in local.param_arns : "${a}/ladder/*"]
  }
  dynamic "statement" {
    # #125: the registry form reads the backend registry parameter
    for_each = local.registry_mode ? [local.backends_param] : []
    content {
      sid       = "BackendRegistry"
      actions   = ["ssm:GetParameter"]
      resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:parameter${statement.value}"]
    }
  }
  statement {
    # disk reports stay under the deployment prefix for every file system: the guest knows only that one (#125)
    sid       = "DiskReportCleanup"
    actions   = ["ssm:DeleteParameter"]
    resources = ["${local.param_arn}/disks/*"]
  }
  statement {
    sid     = "OntapSecret"
    actions = ["secretsmanager:GetSecretValue"]
    # #125: exactly the registry's secrets, never a wildcard (the single form: ontap_secret_arn)
    resources = distinct([for k in local.backend_keys : local.backends[k].ontap_secret_arn])
  }
  dynamic "statement" {
    # #315: a secret on a customer managed key needs kms:Decrypt on it, and only for Secrets Manager's use
    for_each = length(var.secret_kms_key_arns) > 0 ? [1] : []
    content {
      sid       = "OntapSecretKey"
      actions   = ["kms:Decrypt"]
      resources = var.secret_kms_key_arns
      condition {
        test     = "StringEquals"
        variable = "kms:ViaService"
        values   = ["secretsmanager.${local.region}.amazonaws.com"]
      }
    }
  }
  statement {
    sid       = "Alerts"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    # #316: who started an attach Automation (ExecutedBy): an instance may attach only itself.
    sid       = "AttachStarter"
    actions   = ["ssm:GetAutomationExecution"]
    resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-execution/*"]
  }
  statement {
    # #150: start the EarlyTrigger Automation (definition, document and execution must all be allowed, L-27).
    sid     = "EarlyTrigger"
    actions = ["ssm:StartAutomationExecution"]
    resources = [
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-definition/${var.name_prefix}-EarlyTrigger:*",
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:document/${var.name_prefix}-EarlyTrigger",
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-execution/*",
    ]
  }
  statement {
    sid       = "EarlyTriggerPassRole"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.automation.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ssm.amazonaws.com"]
    }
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
  tags               = local.tags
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
      aws_ssm_document.post_launch_trigger.arn, # #150: EarlyTrigger runs the trigger on the launched instance
      "arn:${local.partition}:ec2:${local.region}:${local.account_id}:instance/*",
    ]
  }
  statement {
    actions = [
      "ssm:DescribeInstanceInformation", "ssm:ListCommands", "ssm:ListCommandInvocations",
      "ssm:GetCommandInvocation", "ssm:DescribeAutomationExecutions",
      "drs:DescribeRecoveryInstances", # #150: EarlyTrigger waits for DRS to register the instance
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "automation" {
  name   = "automation"
  role   = aws_iam_role.automation.id
  policy = data.aws_iam_policy_document.automation.json
}

# --------------------------------------------- recovery instance profile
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

# Status page disk report (display only). Not scoped per instance: SSM parameter names cannot carry the
# role-session instance ID through IAM policy variables, so any guest can overwrite any report.
data "aws_iam_policy_document" "disk_report" {
  statement {
    actions   = ["ssm:PutParameter"]
    resources = ["${local.param_arn}/disks/*"]
  }
}

resource "aws_iam_role_policy" "recovery_disk_report" {
  name   = "fsxn-dr-disk-report"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.disk_report.json
}

# Recovery/drill instances launched by DRS (same profile for both; DRS has one launch template).
# They need no access to the host records or ONTAP: everything privileged runs in the Lambda. AmazonSSMManagedInstanceCore
# allows ssm:GetParameter* on every parameter, so the host records are denied explicitly (#316, recovery_no_records).
resource "aws_iam_role" "recovery" {
  name               = "${var.name_prefix}-recovery"
  assume_role_policy = data.aws_iam_policy_document.ec2_trust.json
  tags               = local.tags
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
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-definition/${aws_ssm_document.attach_luns.name}:*",
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:document/${aws_ssm_document.attach_luns.name}",
      "arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-execution/*",
    ]
  }
  statement {
    actions   = ["ssm:GetAutomationExecution"]
    resources = ["arn:${local.partition}:ssm:${local.region}:${local.account_id}:automation-execution/*"]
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

# #316: a compromised replica must not read the host records (IQNs, instance ids, settings) of any backend.
data "aws_iam_policy_document" "recovery_no_records" {
  statement {
    sid       = "NoHostRecords"
    effect    = "Deny"
    actions   = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory"]
    resources = flatten([for a in distinct(local.param_arns) : ["${a}/host", "${a}/host/*"]])
  }
}

resource "aws_iam_role_policy" "recovery_no_records" {
  name   = "fsxn-dr-no-host-records"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.recovery_no_records.json
}

resource "aws_iam_role_policy" "recovery_logs" {
  name   = "fsxn-dr-guest-logs"
  role   = aws_iam_role.recovery.id
  policy = data.aws_iam_policy_document.guest_logs.json
}

resource "aws_iam_instance_profile" "recovery" {
  name = "${var.name_prefix}-recovery"
  role = aws_iam_role.recovery.name
  tags = local.tags
}

# ------------------------------------------- DRS operator permissions
# Attach to whoever starts drills/recoveries: DRS sends the post-launch Command with the caller's
# credentials (G-26).
data "aws_iam_policy_document" "drs_operator" {
  statement {
    actions = ["ssm:SendCommand"]
    resources = [
      aws_ssm_document.post_launch_trigger.arn,
      "arn:${local.partition}:ec2:${local.region}:${local.account_id}:instance/*",
    ]
  }
  statement {
    # DRS launches the instance with the caller's credentials, with the recovery instance profile
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.recovery.arn]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_policy" "drs_operator" {
  name        = "${var.name_prefix}-drs-operator"
  description = "Extra permissions for identities that start DRS drills/recoveries with the FSxN post-launch action"
  policy      = data.aws_iam_policy_document.drs_operator.json
  tags        = local.tags
}
