# #125 phase 2: the module's two forms. Mock providers, so no AWS credentials are needed:
#   terraform -chdir=modules/orchestrator init -backend=false && terraform -chdir=modules/orchestrator test
# The single form (fsxn_management_ip, svm_name, ...) must render exactly what it always did; the registry form
# (file_systems) renders the backend registry parameter and lets the Lambda read only the registry's secrets.

mock_provider "aws" {
  # the provider validates policy JSON even under a mock; the tests read the documents' statements instead
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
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

mock_provider "archive" {}

variables {
  environment                 = "test"
  vpc_id                      = "vpc-0123456789abcdef0"
  lambda_subnet_ids           = ["subnet-0aaaaaaaaaaaaaaaa"]
  dr_subnet_id                = "subnet-0bbbbbbbbbbbbbbbb"
  recovery_security_group_ids = ["sg-0aaaaaaaaaaaaaaaa", "sg-0bbbbbbbbbbbbbbbb"]
}

run "single_form_unchanged" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
  }

  assert {
    condition     = aws_lambda_function.orchestrator.environment[0].variables["ONTAP_HOST"] == "198.51.100.10"
    error_message = "single form: ONTAP_HOST must be the management IP"
  }
  assert {
    condition     = aws_lambda_function.orchestrator.environment[0].variables["SVM_NAME"] == "svm1"
    error_message = "single form: SVM_NAME must be set"
  }
  assert {
    condition     = !contains(keys(aws_lambda_function.orchestrator.environment[0].variables), "BACKENDS_PARAM")
    error_message = "single form: no BACKENDS_PARAM"
  }
  assert {
    condition     = length(aws_ssm_parameter.backends) == 0
    error_message = "single form: no registry parameter"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "OntapSecret"])) == toset([
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin",
    ])
    error_message = "single form: the Lambda may read only ontap_secret_arn"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "HostRecords"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/host/*",
    ])
    error_message = "single form: host records stay under /drs-fsxn"
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.lambda.statement : s if s.sid == "BackendRegistry"]) == 0
    error_message = "single form: no registry read statement"
  }
  assert {
    condition     = keys(aws_vpc_security_group_ingress_rule.fsxn_iscsi) == ["drill"]
    error_message = "single form: the drill iSCSI rule keeps its key"
  }
  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery) == 2
    error_message = "single form: one recovery rule per recovery SG"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.fsxn_mgmt_lambda.security_group_id == "sg-0cccccccccccccccc"
    error_message = "single form: the ONTAP REST rule keeps its address"
  }
  assert {
    condition     = aws_vpc_security_group_egress_rule.drill_iscsi.referenced_security_group_id == "sg-0cccccccccccccccc"
    error_message = "single form: the drill egress rule keeps its address"
  }
  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.fsxn_mgmt_lambda_others) + length(aws_vpc_security_group_egress_rule.drill_iscsi_others) == 0
    error_message = "single form: no rules for other file systems"
  }
  assert {
    condition     = !contains(keys(aws_lambda_function.orchestrator.tags), "drs-fsxn:registry")
    error_message = "single form: no registry tag"
  }
}

run "registry_form" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
        file_system_id    = "fs-0aaaaaaaaaaaaaaaa"
      }
      fs2 = {
        management_ip     = "198.51.100.20"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0dddddddddddddddd"
      }
      fs3 = {
        management_ip     = "198.51.100.30"
        svm_name          = "svm3"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0eeeeeeeeeeeeeeee"
        param_prefix      = "/legacy-fs3"
      }
    }
  }

  assert {
    condition     = aws_lambda_function.orchestrator.environment[0].variables["BACKENDS_PARAM"] == "/drs-fsxn/backends"
    error_message = "registry form: BACKENDS_PARAM names the registry parameter"
  }
  assert {
    condition     = aws_lambda_function.orchestrator.environment[0].variables["PARAM_PREFIX"] == "/drs-fsxn"
    error_message = "registry form: PARAM_PREFIX stays the deployment prefix"
  }
  assert {
    condition = length(setintersection(keys(aws_lambda_function.orchestrator.environment[0].variables),
    ["ONTAP_HOST", "ONTAP_SECRET_ARN", "SVM_NAME"])) == 0
    error_message = "registry form: no single-file-system ONTAP environment"
  }
  assert {
    condition     = aws_ssm_parameter.backends[0].name == "/drs-fsxn/backends"
    error_message = "registry form: the registry parameter is /<name_prefix>/backends"
  }
  assert {
    condition = jsondecode(aws_ssm_parameter.backends[0].value) == {
      default = { ontapHost = "198.51.100.10", secretArn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a", svm = "svm1", fsxId = "fs-0aaaaaaaaaaaaaaaa", paramPrefix = "/drs-fsxn" }
      fs2     = { ontapHost = "198.51.100.20", secretArn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b", svm = "svm2", paramPrefix = "/drs-fsxn-fs2" }
      fs3     = { ontapHost = "198.51.100.30", secretArn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b", svm = "svm3", paramPrefix = "/legacy-fs3" }
    }
    error_message = "registry form: registry JSON"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "OntapSecret"])) == toset([
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a",
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b",
    ])
    error_message = "registry form: the Lambda may read exactly the registry's distinct secrets"
  }
  assert {
    condition     = alltrue([for r in one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "OntapSecret"]) : !strcontains(r, "*")])
    error_message = "registry form: no wildcard in the secret allow-list"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "HostRecords"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/host/*",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn-fs2/host/*",
      "arn:aws:ssm:us-east-1:123456789012:parameter/legacy-fs3/host/*",
    ])
    error_message = "registry form: host records under every prefix"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "HostRecordsList"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/host",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn-fs2/host",
      "arn:aws:ssm:us-east-1:123456789012:parameter/legacy-fs3/host",
    ])
    error_message = "registry form: host record lists under every prefix"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "LadderSamples"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/ladder/*",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn-fs2/ladder/*",
      "arn:aws:ssm:us-east-1:123456789012:parameter/legacy-fs3/ladder/*",
    ])
    error_message = "registry form: ladder samples under every prefix"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "DiskReportCleanup"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/disks/*",
    ])
    error_message = "registry form: disk reports stay under the deployment prefix"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "BackendRegistry"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/backends",
    ])
    error_message = "registry form: the Lambda reads the registry parameter"
  }
  assert {
    condition     = toset(keys(aws_vpc_security_group_ingress_rule.fsxn_iscsi)) == toset(["drill", "drill-fs2", "drill-fs3"])
    error_message = "registry form: one drill iSCSI rule per file system; default keeps the old key"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.fsxn_iscsi["drill-fs2"].security_group_id == "sg-0dddddddddddddddd"
    error_message = "registry form: the fs2 drill rule is on fs2's SG"
  }
  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery) == 6
    error_message = "registry form: 3 file systems x 2 recovery SGs"
  }
  assert {
    condition = [for r in aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery : "${r.security_group_id}<${r.referenced_security_group_id}"] == [
      "sg-0cccccccccccccccc<sg-0aaaaaaaaaaaaaaaa", "sg-0cccccccccccccccc<sg-0bbbbbbbbbbbbbbbb",
      "sg-0dddddddddddddddd<sg-0aaaaaaaaaaaaaaaa", "sg-0dddddddddddddddd<sg-0bbbbbbbbbbbbbbbb",
      "sg-0eeeeeeeeeeeeeeee<sg-0aaaaaaaaaaaaaaaa", "sg-0eeeeeeeeeeeeeeee<sg-0bbbbbbbbbbbbbbbb",
    ]
    error_message = "registry form: recovery rules, default first so its indexes stay 0..n-1"
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.fsxn_mgmt_lambda.security_group_id == "sg-0cccccccccccccccc"
    error_message = "registry form: the default file system keeps the ONTAP REST rule address"
  }
  assert {
    condition     = toset([for r in aws_vpc_security_group_ingress_rule.fsxn_mgmt_lambda_others : r.security_group_id]) == toset(["sg-0dddddddddddddddd", "sg-0eeeeeeeeeeeeeeee"])
    error_message = "registry form: ONTAP REST from the Lambda to every other file system"
  }
  assert {
    condition     = toset([for r in aws_vpc_security_group_egress_rule.drill_iscsi_others : r.referenced_security_group_id]) == toset(["sg-0dddddddddddddddd", "sg-0eeeeeeeeeeeeeeee"])
    error_message = "registry form: drill egress to every other file system"
  }
  assert {
    condition     = aws_lambda_function.orchestrator.tags["drs-fsxn:registry"] == "/drs-fsxn/backends"
    error_message = "registry form: registry tag"
  }
  assert {
    condition     = aws_lambda_function.orchestrator.tags["drs-fsxn:svm"] == "svm1"
    error_message = "registry form: tags describe the default file system"
  }
  assert {
    condition = output.backends == {
      default = { param_prefix = "/drs-fsxn", file_system_id = "fs-0aaaaaaaaaaaaaaaa", svm_name = "svm1" }
      fs2     = { param_prefix = "/drs-fsxn-fs2", file_system_id = "", svm_name = "svm2" }
      fs3     = { param_prefix = "/legacy-fs3", file_system_id = "", svm_name = "svm3" }
    }
    error_message = "registry form: backends output"
  }
}

run "only_file_system_keeps_the_deployment_prefix" {
  command = plan

  variables {
    file_systems = {
      prod = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  assert {
    condition     = jsondecode(aws_ssm_parameter.backends[0].value)["prod"]["paramPrefix"] == "/drs-fsxn"
    error_message = "the only file system keeps /<name_prefix>"
  }
}

run "mixed_forms_refused" {
  command = plan

  variables {
    svm_name = "svm1"
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "no_form_refused" {
  command         = plan
  expect_failures = [aws_lambda_function.orchestrator]
}

run "duplicate_prefix_refused" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
      fs2 = {
        management_ip     = "198.51.100.20"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0dddddddddddddddd"
        param_prefix      = "/drs-fsxn/"
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "duplicate_svm_refused" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
      fs2 = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "bad_key_refused" {
  command = plan

  variables {
    file_systems = {
      "Bad.Key" = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  expect_failures = [var.file_systems]
}

run "bad_prefix_refused" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
        param_prefix      = "no-slash"
      }
    }
  }

  expect_failures = [var.file_systems]
}
