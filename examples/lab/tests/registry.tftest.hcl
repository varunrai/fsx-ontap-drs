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
