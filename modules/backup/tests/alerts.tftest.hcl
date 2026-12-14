# #328: failed backup and copy jobs alert through alert_topic_arn. Mock providers, so no AWS credentials are needed:
#   terraform -chdir=modules/backup init -backend=false && terraform -chdir=modules/backup test

mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_backup_vault" {
    defaults = { arn = "arn:aws:backup:us-east-1:123456789012:backup-vault:drs-fsxn-vault" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/drs-fsxn-backup" }
  }
  override_data {
    target = data.aws_caller_identity.current
    values = { account_id = "123456789012" }
  }
  override_data {
    target = data.aws_partition.current
    values = { partition = "aws" }
  }
  override_data {
    target = data.aws_region.current
    values = { region = "us-east-1" }
  }
}

variables {
  name_prefix = "drs-fsxn"
}

run "no_alerts_by_default" {
  command = plan
  assert {
    condition     = length(aws_cloudwatch_event_rule.failed_jobs) == 0 && output.failed_jobs_rule_name == null
    error_message = "without alert_failed_jobs there must be no alert rule"
  }
}

run "failed_jobs_of_the_vault_go_to_the_topic" {
  command = apply
  variables {
    alert_failed_jobs = true
    alert_topic_arn   = "arn:aws:sns:us-east-1:123456789012:drs-fsxn-alerts"
  }
  assert {
    condition     = aws_cloudwatch_event_target.failed_jobs[0].arn == "arn:aws:sns:us-east-1:123456789012:drs-fsxn-alerts"
    error_message = "the rule must publish to alert_topic_arn"
  }
  assert {
    condition = jsondecode(aws_cloudwatch_event_rule.failed_jobs[0].event_pattern)["$or"] == [
      { "detail-type" = ["Backup Job State Change"],
      detail = { backupVaultName = ["drs-fsxn-vault"], state = ["FAILED", "ABORTED", "EXPIRED"] } },
      { "detail-type" = ["Copy Job State Change"],
      detail = { sourceBackupVaultArn = ["arn:aws:backup:us-east-1:123456789012:backup-vault:drs-fsxn-vault"], state = ["FAILED"] } },
    ]
    error_message = "the rule must match failed backup jobs of the vault and failed copy jobs out of it"
  }
}

run "a_topic_that_is_not_an_sns_arn_is_refused" {
  command = plan
  variables {
    alert_topic_arn = "drs-fsxn-alerts"
  }
  expect_failures = [var.alert_topic_arn]
}

run "alerts_without_a_topic_are_refused" {
  command = plan
  variables {
    alert_failed_jobs = true
  }
  expect_failures = [aws_cloudwatch_event_target.failed_jobs]
}
