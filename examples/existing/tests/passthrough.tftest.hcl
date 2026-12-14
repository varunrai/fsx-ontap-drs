# #312: examples/existing passes the module's inputs through. Mock providers, so no AWS credentials are needed:
#   terraform -chdir=examples/existing init -backend=false && terraform -chdir=examples/existing test

mock_provider "aws" {
  # the provider validates policy JSON even under a mock; nothing here reads the documents
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/mock" }
  }
  mock_resource "aws_lambda_function" {
    defaults = { arn = "arn:aws:lambda:us-east-1:123456789012:function:mock" }
  }
  mock_resource "aws_sns_topic" {
    defaults = { arn = "arn:aws:sns:us-east-1:123456789012:mock" }
  }
  mock_resource "aws_cloudwatch_event_rule" {
    defaults = { arn = "arn:aws:events:us-east-1:123456789012:rule/mock" }
  }
  override_data {
    target = module.orchestrator.data.aws_caller_identity.current
    values = { account_id = "123456789012" }
  }
  override_data {
    target = module.orchestrator.data.aws_partition.current
    values = { partition = "aws" }
  }
  override_data {
    target = module.orchestrator.data.aws_region.current
    values = { region = "us-east-1" }
  }
  override_data {
    target = module.backup[0].data.aws_caller_identity.current
    values = { account_id = "123456789012" }
  }
  override_data {
    target = module.backup[0].data.aws_partition.current
    values = { partition = "aws" }
  }
  override_data {
    target = module.backup[0].data.aws_region.current
    values = { region = "us-east-1" }
  }
}

mock_provider "archive" {}

variables {
  region                      = "us-east-1"
  environment                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  lambda_subnet_ids           = ["subnet-0aaaaaaaaaaaaaaaa"]
  dr_subnet_id                = "subnet-0bbbbbbbbbbbbbbbb"
  recovery_security_group_ids = ["sg-0aaaaaaaaaaaaaaaa"]
}

# Terraform tests read only a child module's outputs, so the other tuning inputs (plain assignments in main.tf) are
# covered by terraform validate; lock_max_hours is checked end to end through the module's output.
run "tuning_inputs_reach_the_module" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    lock_max_hours         = 6
    verified_lock_hours    = 5
    verified_warn_hours    = 2
    anomaly_growth_pct     = 35
    enable_early_trigger   = false
  }

  assert {
    condition     = output.lock_max_hours == 6
    error_message = "lock_max_hours must reach the module and its output"
  }
}

run "two_svms_on_one_security_group" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
      svm2 = {
        management_ip               = "198.51.100.10"
        svm_name                    = "svm2"
        ontap_secret_arn            = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id           = "sg-0cccccccccccccccc"
        manage_security_group_rules = false
      }
    }
  }

  assert {
    condition     = keys(module.orchestrator.backends) == ["default", "svm2"]
    error_message = "the two-SVM layout must plan when the second entry sets manage_security_group_rules = false"
  }
}

# #328: enable_backup deploys modules/backup next to the orchestrator; failed jobs alert on the orchestrator's topic
run "backup_is_off_by_default" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
  }

  assert {
    condition     = output.backup_vault_name == null && output.backup_failed_jobs_rule == null
    error_message = "no backup without enable_backup"
  }
}

run "backup_wired_with_alerts" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    enable_backup          = true
    backup_retention_days  = 35
  }

  assert {
    condition     = output.backup_vault_name == "drs-fsxn-vault" && output.backup_failed_jobs_rule == "drs-fsxn-backup-failed"
    error_message = "enable_backup must deploy the vault and the failed-jobs alert"
  }
}
