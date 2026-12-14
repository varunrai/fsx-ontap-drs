# #180: the independent copy of the protected FSx for ONTAP volumes, outside the file system. onboard.sh tags each
# protected volume drs-fsxn:protect=true; this plan backs up every FSx volume in the account and Region with that tag.

data "aws_partition" "current" {}
data "aws_region" "current" {}
data "aws_caller_identity" "current" {}

locals {
  protect_tag_key   = "drs-fsxn:protect"
  protect_tag_value = "true"
}

resource "aws_backup_vault" "this" {
  name          = "${var.name_prefix}-vault"
  force_destroy = var.force_destroy
  tags          = var.tags
}

resource "aws_backup_logically_air_gapped_vault" "this" {
  count              = var.air_gapped ? 1 : 0
  name               = "${var.name_prefix}-air-gapped"
  min_retention_days = var.air_gapped_retention_days
  max_retention_days = 36500
  tags               = var.tags
}

resource "aws_backup_plan" "this" {
  name = "${var.name_prefix}-plan"
  tags = var.tags

  rule {
    rule_name         = "protected-fsx-volumes"
    target_vault_name = aws_backup_vault.this.name
    schedule          = var.schedule

    lifecycle {
      delete_after = var.retention_days
    }

    dynamic "copy_action" {
      for_each = var.air_gapped ? [aws_backup_logically_air_gapped_vault.this[0].arn] : []
      content {
        destination_vault_arn = copy_action.value
        lifecycle {
          delete_after = var.air_gapped_retention_days
        }
      }
    }

    dynamic "copy_action" {
      for_each = var.copy_to_vault_arn == "" ? [] : [var.copy_to_vault_arn]
      content {
        destination_vault_arn = copy_action.value
        lifecycle {
          delete_after = var.copy_retention_days
        }
      }
    }
  }
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["backup.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "backup" {
  name               = "${var.name_prefix}-backup"
  assume_role_policy = data.aws_iam_policy_document.assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy_attachment" "backup" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}

resource "aws_iam_role_policy_attachment" "restore" {
  role       = aws_iam_role.backup.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForRestores"
}

resource "aws_backup_selection" "protected" {
  name         = "${var.name_prefix}-protected"
  plan_id      = aws_backup_plan.this.id
  iam_role_arn = aws_iam_role.backup.arn
  # FSx volumes only, and only those onboard.sh tagged.
  resources = ["arn:${data.aws_partition.current.partition}:fsx:${data.aws_region.current.region}:${data.aws_caller_identity.current.account_id}:volume/*"]

  condition {
    string_equals {
      key   = "aws:ResourceTag/${local.protect_tag_key}"
      value = local.protect_tag_value
    }
  }
}

# #328: failed backup and copy jobs raise an alert (AWS Backup itself only records them). Backup job events name the
# vault; copy job events name only vault ARNs, so a copy is matched by its source vault.
resource "aws_cloudwatch_event_rule" "failed_jobs" {
  count       = var.alert_failed_jobs ? 1 : 0
  name        = "${var.name_prefix}-backup-failed"
  description = "AWS Backup: a job of the DRS-FSxN vault failed"
  tags        = var.tags
  event_pattern = jsonencode({
    source = ["aws.backup"]
    "$or" = [
      { "detail-type" = ["Backup Job State Change"],
      detail = { backupVaultName = [aws_backup_vault.this.name], state = ["FAILED", "ABORTED", "EXPIRED"] } },
      { "detail-type" = ["Copy Job State Change"],
      detail = { sourceBackupVaultArn = [aws_backup_vault.this.arn], state = ["FAILED"] } },
    ]
  })
}

resource "aws_cloudwatch_event_target" "failed_jobs" {
  count = var.alert_failed_jobs ? 1 : 0
  rule  = aws_cloudwatch_event_rule.failed_jobs[0].name
  arn   = var.alert_topic_arn
  lifecycle {
    precondition {
      condition     = var.alert_topic_arn != ""
      error_message = "alert_failed_jobs needs alert_topic_arn."
    }
  }
  input_transformer {
    input_paths = {
      type     = "$.detail-type"
      state    = "$.detail.state"
      resource = "$.detail.resourceArn"
      reason   = "$.detail.statusMessage"
    }
    input_template = "\"DRS-FSxN AWS Backup: <type> <state> for <resource>: <reason>\""
  }
}
