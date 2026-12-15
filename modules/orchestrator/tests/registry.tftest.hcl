# #125 phase 2: the module's two forms. Mock providers, so no AWS credentials are needed:
#   terraform -chdir=modules/orchestrator init -backend=false && terraform -chdir=modules/orchestrator test
# The single form (fsxn_management_ip, svm_name, ...) must render exactly what it always did; the registry form
# (file_systems) renders the backend registry parameter and lets the Lambda read only the registry's secrets.

mock_provider "aws" {
  # the provider validates policy JSON even under a mock; the tests read the documents' statements instead
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  # apply runs need ARN-shaped values where the provider validates them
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
    condition = [for r in aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery : "${r.security_group_id}<${r.referenced_security_group_id}"] == [
      "sg-0cccccccccccccccc<sg-0aaaaaaaaaaaaaaaa", "sg-0cccccccccccccccc<sg-0bbbbbbbbbbbbbbbb",
    ]
    error_message = "registry form: the default file system keeps the single form's recovery rules and indexes"
  }
  assert {
    # keyed by name and recovery index, so adding a file system never shifts another one's rules
    condition = { for k, r in aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery_others : k => "${r.security_group_id}<${r.referenced_security_group_id}" } == {
      "fs2/0" = "sg-0dddddddddddddddd<sg-0aaaaaaaaaaaaaaaa", "fs2/1" = "sg-0dddddddddddddddd<sg-0bbbbbbbbbbbbbbbb",
      "fs3/0" = "sg-0eeeeeeeeeeeeeeee<sg-0aaaaaaaaaaaaaaaa", "fs3/1" = "sg-0eeeeeeeeeeeeeeee<sg-0bbbbbbbbbbbbbbbb",
    }
    error_message = "registry form: recovery rules of the other file systems, keyed by name/index"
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
      default = { param_prefix = "/drs-fsxn", file_system_id = "fs-0aaaaaaaaaaaaaaaa", svm_name = "svm1", security_group_id = "sg-0cccccccccccccccc" }
      fs2     = { param_prefix = "/drs-fsxn-fs2", file_system_id = "", svm_name = "svm2", security_group_id = "sg-0dddddddddddddddd" }
      fs3     = { param_prefix = "/legacy-fs3", file_system_id = "", svm_name = "svm3", security_group_id = "sg-0eeeeeeeeeeeeeeee" }
    }
    error_message = "registry form: backends output"
  }
}

run "only_default_keeps_the_deployment_prefix" {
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
    condition     = jsondecode(aws_ssm_parameter.backends[0].value)["prod"]["paramPrefix"] == "/drs-fsxn-prod"
    error_message = "a lone file system not named default gets /<name_prefix>-<name>, so adding another never moves it"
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

run "status_page_single_form_unchanged" {
  command = apply # mocked: every value is known, so the rendered STATUS_CONFIG can be decoded

  variables {
    fsxn_security_group_id  = "sg-0cccccccccccccccc"
    fsxn_management_ip      = "198.51.100.10"
    svm_name                = "svm1"
    ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    fsxn_file_system_id     = "fs-0aaaaaaaaaaaaaaaa"
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-ro"
  }

  assert {
    condition     = !contains(keys(jsondecode(aws_lambda_function.status[0].environment[0].variables["STATUS_CONFIG"])), "backends")
    error_message = "single form: no explicit backends list"
  }
  assert {
    condition     = jsondecode(aws_lambda_function.status[0].environment[0].variables["STATUS_CONFIG"])["discover"] == true
    error_message = "single form: tag discovery stays on"
  }
  assert {
    condition     = aws_lambda_function.status[0].environment[0].variables["STATUS_ONTAP_SECRET_ARN"] == "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-ro"
    error_message = "single form: the status secret"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.status[0].statement : s.resources if s.sid == "StatusOntapSecret"])) == toset([
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-ro",
    ])
    error_message = "single form: the status role reads only the status secret"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.status[0].statement : s.resources if s.sid == "HostAndDiskRecordsRead"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/*",
    ])
    error_message = "single form: records read under /drs-fsxn"
  }
}

run "status_page_registry" {
  command = apply # mocked: every value is known, so the rendered STATUS_CONFIG can be decoded

  variables {
    enable_status_page = true
    file_systems = {
      default = {
        management_ip           = "198.51.100.10"
        svm_name                = "svm1"
        ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id       = "sg-0cccccccccccccccc"
        file_system_id          = "fs-0aaaaaaaaaaaaaaaa"
        status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-a"
      }
      fs2 = {
        management_ip           = "198.51.100.20"
        svm_name                = "svm2"
        ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id       = "sg-0dddddddddddddddd"
        file_system_id          = "fs-0bbbbbbbbbbbbbbbb"
        status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-b"
        status_ontap_host       = "198.51.100.21"
      }
    }
  }

  assert {
    condition = [for b in jsondecode(aws_lambda_function.status[0].environment[0].variables["STATUS_CONFIG"])["backends"] :
      [b.name, b.registryName, b.fsxId, b.svm, b.paramPrefix, b.diskPrefix, b.ontapHost, b.secretArn]] == [
      ["default", "default", "fs-0aaaaaaaaaaaaaaaa", "svm1", "/drs-fsxn", "/drs-fsxn", "198.51.100.10", "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-a"],
      ["fs2", "fs2", "fs-0bbbbbbbbbbbbbbbb", "svm2", "/drs-fsxn-fs2", "/drs-fsxn", "198.51.100.21", "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-b"],
    ]
    error_message = "registry form: every file system, default first, each with its own read-only secret"
  }
  assert {
    condition     = jsondecode(aws_lambda_function.status[0].environment[0].variables["STATUS_CONFIG"])["discover"] == false
    error_message = "registry form: the explicit list replaces tag discovery"
  }
  assert {
    condition     = aws_lambda_function.status[0].environment[0].variables["STATUS_ONTAP_SECRET_ARN"] == "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-a"
    error_message = "registry form: the primary secret is the first file system's"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.status[0].statement : s.resources if s.sid == "StatusOntapSecret"])) == toset([
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-a",
      "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-b",
    ])
    error_message = "registry form: the status role reads both read-only secrets and no admin secret"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.status[0].statement : s.resources if s.sid == "HostAndDiskRecordsRead"])) == toset([
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn/*",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn-fs2",
      "arn:aws:ssm:us-east-1:123456789012:parameter/drs-fsxn-fs2/*",
    ])
    error_message = "registry form: records read under both prefixes"
  }
}

run "status_secret_required" {
  command = plan

  variables {
    enable_status_page = true
    file_systems = {
      default = {
        management_ip           = "198.51.100.10"
        svm_name                = "svm1"
        ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id       = "sg-0cccccccccccccccc"
        file_system_id          = "fs-0aaaaaaaaaaaaaaaa"
        status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ro-a"
      }
      fs2 = {
        management_ip     = "198.51.100.20"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0dddddddddddddddd"
        file_system_id    = "fs-0bbbbbbbbbbbbbbbb"
      }
    }
  }

  expect_failures = [aws_lambda_function.status]
}

# Two SVMs of one file system share its security group: the second entry must not create the same rules again
# (AWS refuses a duplicate rule at apply).
run "shared_security_group_refused" {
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
        management_ip     = "198.51.100.10"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "shared_security_group_rules_once" {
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
    condition = (keys(aws_vpc_security_group_ingress_rule.fsxn_iscsi) == ["drill"]
      && length(aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery_others) == 0
      && length(aws_vpc_security_group_ingress_rule.fsxn_mgmt_lambda_others) == 0
    && length(aws_vpc_security_group_egress_rule.drill_iscsi_others) == 0)
    error_message = "a file system with manage_security_group_rules = false gets no rules"
  }
}

run "first_file_system_keeps_its_rules" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip               = "198.51.100.10"
        svm_name                    = "svm1"
        ontap_secret_arn            = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id           = "sg-0cccccccccccccccc"
        manage_security_group_rules = false
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

# #315: secrets on a customer managed KMS key. Only Secrets Manager may use the key for the roles.
run "customer_managed_secret_keys" {
  command = plan

  variables {
    fsxn_security_group_id  = "sg-0cccccccccccccccc"
    fsxn_management_ip      = "198.51.100.10"
    svm_name                = "svm1"
    ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    fsxn_file_system_id     = "fs-0aaaaaaaaaaaaaaaa"
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-ro"
    secret_kms_key_arns     = ["arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"]
  }

  assert {
    condition     = toset(one([for s in data.aws_iam_policy_document.lambda.statement : s.resources if s.sid == "OntapSecretKey"])) == toset(["arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"])
    error_message = "the orchestrator role gets kms:Decrypt on the listed key"
  }
  assert {
    condition = toset(one([for s in data.aws_iam_policy_document.lambda.statement :
      [for c in s.condition : "${c.test} ${c.variable} ${join(",", tolist(c.values))}"] if s.sid == "OntapSecretKey"
    ])) == toset(["StringEquals kms:ViaService secretsmanager.us-east-1.amazonaws.com"])
    error_message = "the orchestrator role may use the key only through Secrets Manager"
  }
  assert {
    condition     = toset(one([for s in data.aws_iam_policy_document.status[0].statement : s.resources if s.sid == "StatusOntapSecretKey"])) == toset(["arn:aws:kms:us-east-1:123456789012:key/1234abcd-12ab-34cd-56ef-1234567890ab"])
    error_message = "the status page role gets kms:Decrypt on the listed key"
  }
}

run "no_secret_keys_no_kms_grant" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
  }

  assert {
    condition     = length([for s in data.aws_iam_policy_document.lambda.statement : s if s.sid == "OntapSecretKey"]) == 0
    error_message = "without secret_kms_key_arns there is no kms:Decrypt"
  }
}

run "a_key_alias_is_refused" {
  command = plan

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    secret_kms_key_arns    = ["alias/ontap-secrets"]
  }

  expect_failures = [var.secret_kms_key_arns]
}


# #317: input validation and limits
run "an_empty_discovery_prefix_is_refused" {
  command = plan

  variables {
    fsxn_security_group_id       = "sg-0cccccccccccccccc"
    fsxn_management_ip           = "198.51.100.10"
    svm_name                     = "svm1"
    ontap_secret_arn             = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    status_discovery_name_prefix = ""
  }

  expect_failures = [var.status_discovery_name_prefix]
}

run "the_admin_secret_is_refused_as_the_status_secret" {
  command = plan

  variables {
    fsxn_security_group_id  = "sg-0cccccccccccccccc"
    fsxn_management_ip      = "198.51.100.10"
    svm_name                = "svm1"
    ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    fsxn_file_system_id     = "fs-0aaaaaaaaaaaaaaaa"
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "an_unshared_group_without_rules_is_refused" {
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
        management_ip               = "198.51.100.20"
        svm_name                    = "svm2"
        ontap_secret_arn            = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id           = "sg-0dddddddddddddddd"
        manage_security_group_rules = false
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "disk_reports_target_this_deployment_and_the_registry_can_grow" {
  command = plan

  variables {
    file_systems = {
      default = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
    }
  }

  assert {
    condition     = one([for t in aws_ssm_association.disk_report.targets : "${t.key}=${join(",", t.values)}"]) == "tag:drs-fsxn:deployment=drs-fsxn"
    error_message = "the DiskReport association targets this deployment's hosts only"
  }
  assert {
    condition     = aws_ssm_parameter.backends[0].tier == "Intelligent-Tiering"
    error_message = "the registry parameter must be able to grow past 4 KB"
  }
}

# #314: without a "default" entry the primary is named, so adding a file system never moves its rules
run "several_without_default_need_a_primary" {
  command = plan

  variables {
    file_systems = {
      prod = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
      archive = {
        management_ip     = "198.51.100.20"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0dddddddddddddddd"
      }
    }
  }

  expect_failures = [aws_lambda_function.orchestrator]
}

run "a_named_primary_keeps_its_rule_addresses" {
  command = plan

  variables {
    primary_file_system = "prod"
    file_systems = {
      prod = {
        management_ip     = "198.51.100.10"
        svm_name          = "svm1"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-a"
        security_group_id = "sg-0cccccccccccccccc"
      }
      archive = {
        management_ip     = "198.51.100.20"
        svm_name          = "svm2"
        ontap_secret_arn  = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-b"
        security_group_id = "sg-0dddddddddddddddd"
      }
    }
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery[0].security_group_id == "sg-0cccccccccccccccc"
    error_message = "the named primary (prod) keeps the unkeyed recovery rule, although archive sorts first"
  }
  assert {
    condition     = keys(aws_vpc_security_group_ingress_rule.fsxn_iscsi_recovery_others) == ["archive/0", "archive/1"]
    error_message = "the other file system's rules are keyed by name"
  }
}

run "an_unknown_primary_is_refused" {
  command = plan

  variables {
    primary_file_system = "nope"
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

# The AWS managed VPC policy allows logs:CreateLogGroup on "*", so a late log delivery during destroy re-created
# the function's log group after Terraform had deleted it. Terraform owns the groups; the roles deny creating them.
run "functions_cannot_create_log_groups" {
  command = plan

  variables {
    fsxn_security_group_id  = "sg-0cccccccccccccccc"
    fsxn_management_ip      = "198.51.100.10"
    svm_name                = "svm1"
    ontap_secret_arn        = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
    enable_status_page      = true
    status_ontap_secret_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-ro"
    fsxn_file_system_id     = "fs-0aaaaaaaaaaaaaaaa"
  }

  assert {
    condition     = length([for s in data.aws_iam_policy_document.lambda.statement : s if s.effect == "Deny" && contains(s.actions, "logs:CreateLogGroup") && contains(s.resources, "*")]) == 1
    error_message = "the orchestrator role must deny logs:CreateLogGroup"
  }
  assert {
    condition     = length([for s in data.aws_iam_policy_document.status[0].statement : s if s.effect == "Deny" && contains(s.actions, "logs:CreateLogGroup") && contains(s.resources, "*")]) == 1
    error_message = "the status page role must deny logs:CreateLogGroup"
  }
}

# DRS launches the drill and recovery instances with the caller's credentials, so an operator who is not an
# administrator needs to pass the recovery role to EC2 (lab run 13, T-17c).
run "operator_may_pass_the_recovery_role" {
  command = apply

  variables {
    fsxn_security_group_id = "sg-0cccccccccccccccc"
    fsxn_management_ip     = "198.51.100.10"
    svm_name               = "svm1"
    ontap_secret_arn       = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ontap-admin"
  }

  assert {
    condition = length([for s in data.aws_iam_policy_document.drs_operator.statement : s
      if contains(s.actions, "iam:PassRole") && toset(s.resources) == toset([aws_iam_role.recovery.arn]) &&
    anytrue([for c in s.condition : c.variable == "iam:PassedToService" && toset(c.values) == toset(["ec2.amazonaws.com"])])]) == 1
    error_message = "the operator policy must allow passing the recovery role to EC2, and only that"
  }
}
