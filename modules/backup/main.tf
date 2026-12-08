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
