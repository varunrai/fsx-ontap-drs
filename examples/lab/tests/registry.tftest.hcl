# #125 phase 3: the lab runs one orchestrator with file_systems. Mock providers, so no AWS credentials are needed:
#   terraform -chdir=examples/lab init -backend=false && terraform -chdir=examples/lab test
# The primary file system is registered as "default" (prefix /<name_prefix>); every additional_file_systems name
# is registered under its own name (prefix /<name_prefix>-<name>).

mock_provider "aws" {
  # the provider validates policy JSON even under a mock
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_data "aws_ssm_parameter" {
    defaults = { value = "ami-0aaaaaaaaaaaaaaaa" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
  mock_data "aws_availability_zones" {
    defaults = { names = ["us-east-1a", "us-east-1b"] }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_region" {
    defaults = { region = "us-east-1", name = "us-east-1" }
  }

}

mock_provider "random" {}
mock_provider "archive" {}

variables {
  region      = "us-east-1"
  creator_tag = "test"
}

run "one_file_system" {
  command = plan

  assert {
    condition     = keys(module.orchestrator.backends) == ["default"]
    error_message = "one file system: the registry holds only default"
  }
  assert {
    condition     = module.orchestrator.backends["default"].param_prefix == "/drs-fsxn"
    error_message = "default keeps the deployment prefix"
  }
}

run "two_extra_file_systems" {
  command = plan

  variables {
    additional_file_systems = { secondary = ["APP03"], third = ["APP04"] }
  }

  assert {
    condition     = keys(module.orchestrator.backends) == ["default", "secondary", "third"]
    error_message = "registry names: default plus each additional_file_systems name"
  }
  assert {
    condition     = module.orchestrator.backends["secondary"].param_prefix == "/drs-fsxn-secondary"
    error_message = "an extra file system gets /<name_prefix>-<name>"
  }
  assert {
    condition     = output.host_backends["APP03"].backend == "secondary" && output.host_backends["APP01"].backend == "default"
    error_message = "host_backends carries the registry name of each host's file system"
  }
}

run "extra_named_default" {
  command = plan

  variables {
    additional_file_systems = { default = ["APP03"] }
  }

  expect_failures = [var.additional_file_systems]
}

run "extra_named_primary" {
  command = plan

  variables {
    additional_file_systems = { primary = ["APP03"] }
  }

  expect_failures = [var.additional_file_systems]
}

run "status_secret_for_unknown_name" {
  command = plan

  variables {
    additional_status_ontap = { nope = { secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:x" } }
  }

  expect_failures = [var.additional_status_ontap]
}

run "extra_file_system_prefix_in_host_backends" {
  command = plan

  variables {
    additional_file_systems = { secondary = ["APP03"] }
  }

  assert {
    condition     = output.host_backends["APP03"].param_prefix == "/drs-fsxn-secondary" && output.host_backends["APP01"].param_prefix == "/drs-fsxn"
    error_message = "host_backends gives each host the SSM prefix of its own file system"
  }
}

# Each file system's entry carries its own FSxN security group, and the module adds the drill iSCSI ingress rule to
# that group (the ids are fixed at plan so the assertion can compare them).
run "each_file_system_keeps_its_security_group" {
  command = plan

  override_resource {
    target          = aws_security_group.fsxn["primary"]
    override_during = plan
    values          = { id = "sg-0aaaaaaaaaaaaaaaa" }
  }
  override_resource {
    target          = aws_security_group.fsxn["secondary"]
    override_during = plan
    values          = { id = "sg-0bbbbbbbbbbbbbbbb" }
  }

  variables {
    additional_file_systems = { secondary = ["APP03"] }
  }

  assert {
    condition     = output.backends["secondary"].security_group_id == "sg-0bbbbbbbbbbbbbbbb" && output.backends["default"].security_group_id == "sg-0aaaaaaaaaaaaaaaa"
    error_message = "each registry entry carries its own file system's FSxN security group"
  }
}

# The hosted status page needs a read-only ONTAP user on every file system: the lab names the missing one.
run "status_page_needs_a_secret_per_file_system" {
  command = plan

  variables {
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro"
    additional_file_systems = { secondary = ["APP03"] }
  }

  expect_failures = [var.additional_status_ontap]
}

run "status_page_with_a_secret_per_file_system" {
  command = plan

  variables {
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro"
    additional_file_systems = { secondary = ["APP03"] }
    additional_status_ontap = { secondary = { secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro2" } }
  }
}

# #238: a second SVM on the primary file system is its own registry entry (prefix /<name_prefix>-<name>) with its
# own lab sources; it shares the file system, its admin secret and its security group (rules owned by default).
run "second_svm_on_primary" {
  command = plan

  variables {
    additional_svms = { test = ["APP05"] }
  }

  override_resource {
    target          = aws_security_group.fsxn["primary"]
    override_during = plan
    values          = { id = "sg-0aaaaaaaaaaaaaaaa" }
  }

  assert {
    condition     = keys(module.orchestrator.backends) == ["default", "test"]
    error_message = "registry names: default plus each additional_svms name"
  }
  assert {
    condition     = output.host_backends["APP05"].backend == "test" && output.host_backends["APP05"].param_prefix == "/drs-fsxn-test" && output.host_backends["APP05"].svm_name == "svm_test"
    error_message = "the second SVM's host has its own registry name, prefix and SVM"
  }
  assert {
    condition     = output.backends["test"].security_group_id == "sg-0aaaaaaaaaaaaaaaa" && output.backends["test"].svm_name == "svm_test"
    error_message = "the second SVM uses the primary file system's security group"
  }
  assert {
    condition     = keys(output.fsx_file_system_ids) == ["primary"]
    error_message = "a second SVM adds no file system"
  }
  assert {
    condition     = contains(keys(aws_fsx_ontap_volume.lab), "test/app05_data")
    error_message = "the second SVM's host gets its volume in that SVM"
  }
}

run "second_svm_and_second_file_system" {
  command = plan

  variables {
    additional_file_systems = { secondary = ["APP03"] }
    additional_svms         = { test = ["APP05"] }
  }

  assert {
    condition     = keys(module.orchestrator.backends) == ["default", "secondary", "test"]
    error_message = "registry names: default, the extra file system and the extra SVM"
  }
}

run "svm_named_like_a_file_system" {
  command = plan

  variables {
    additional_file_systems = { secondary = ["APP03"] }
    additional_svms         = { secondary = ["APP05"] }
  }

  expect_failures = [var.additional_svms]
}

run "svm_named_default" {
  command = plan

  variables {
    additional_svms = { default = ["APP05"] }
  }

  expect_failures = [var.additional_svms]
}

run "svm_host_repeated" {
  command = plan

  variables {
    additional_svms = { test = ["APP01"] }
  }

  expect_failures = [var.additional_svms]
}

run "status_page_needs_a_secret_for_the_svm" {
  command = plan

  variables {
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro"
    additional_svms         = { test = ["APP05"] }
  }

  expect_failures = [var.additional_status_ontap]
}

# #313: an extra file system is named after its key, so adding one never renames (and replaces) another
run "extra_file_systems_are_named_by_key" {
  command = plan

  variables {
    additional_file_systems = { secondary = ["APP03"], aaa = ["APP04"] }
  }

  assert {
    condition     = aws_security_group.fsxn["secondary"].name == "drs-fsxn-secondary-fsxn" && aws_security_group.fsxn["aaa"].name == "drs-fsxn-aaa-fsxn"
    error_message = "each extra file system's security group is named <name_prefix>-<name>, whatever the other names"
  }
}

run "an_old_lab_keeps_its_position_names" {
  command = plan

  variables {
    additional_file_systems         = { secondary = ["APP03"] }
    additional_file_system_prefixes = { secondary = "drs-fsxn2" }
  }

  assert {
    condition     = aws_security_group.fsxn["secondary"].name == "drs-fsxn2-fsxn"
    error_message = "additional_file_system_prefixes keeps a lab's old name"
  }
}
