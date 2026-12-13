data "archive_file" "orchestrator" {
  type        = "zip"
  source_dir  = "${path.module}/../../src/orchestrator"
  output_path = "${path.module}/.build/orchestrator.zip"
  excludes    = ["tests", "drs_fsxn/__pycache__"]
}

resource "aws_cloudwatch_log_group" "orchestrator" {
  name              = "/aws/lambda/${var.name_prefix}-orchestrator"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_cloudwatch_log_group" "guest" {
  name              = "/${var.name_prefix}/guest-attach"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_lambda_function" "orchestrator" {
  function_name    = "${var.name_prefix}-orchestrator"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  handler          = "drs_fsxn.handler.lambda_handler"
  filename         = data.archive_file.orchestrator.output_path
  source_code_hash = data.archive_file.orchestrator.output_base64sha256
  # The longest Automation Lambda step (Prepare, aws:invokeLambdaFunction) times out at 600 s; keep Lambda below it.
  timeout     = 540
  memory_size = 256

  vpc_config {
    subnet_ids         = var.lambda_subnet_ids
    security_group_ids = [aws_security_group.lambda.id]
  }

  environment {
    # #125: the single form names its one file system here; the registry form names the registry parameter instead.
    variables = merge(local.registry_mode ? tomap({
      BACKENDS_PARAM = aws_ssm_parameter.backends[0].name # a reference: the Lambda switches only once it exists
      }) : tomap({
      ONTAP_HOST       = var.fsxn_management_ip
      ONTAP_SECRET_ARN = var.ontap_secret_arn
      SVM_NAME         = var.svm_name
      }), {
      ONTAP_VERIFY_TLS            = tostring(var.ontap_verify_tls)
      PARAM_PREFIX                = local.param_prefix
      QOS_POLICY_NAME             = "drs_drill_qos"
      QOS_MAX_IOPS                = tostring(var.drill_qos_max_iops)
      QOS_MAX_MBPS                = tostring(var.drill_qos_max_mbps)
      DRILL_TTL_HOURS             = tostring(var.drill_ttl_hours)
      LOCK_MAX_HOURS              = tostring(var.lock_max_hours)
      VERIFIED_LOCK_HOURS         = tostring(var.verified_lock_hours)
      VERIFIED_WARN_HOURS         = tostring(var.verified_warn_hours)
      ANOMALY_GROWTH_PCT          = tostring(var.anomaly_growth_pct)
      ISOLATED_SECURITY_GROUP_IDS = aws_security_group.isolated.id
      DRILL_SECURITY_GROUP_IDS    = join(",", [aws_security_group.isolated.id, aws_security_group.drill_iscsi.id])
      RECOVERY_SECURITY_GROUP_IDS = join(",", var.recovery_security_group_ids)
      SNS_TOPIC_ARN               = aws_sns_topic.alerts.arn
      FENCE_WAIT_SECONDS          = "0" # #152: the forced initiator removal is the fence; no wait for old sessions
      ENABLE_LAB_ACTIONS          = tostring(var.enable_lab_actions)
      # same name as aws_ssm_document.early_trigger (referencing it would be a cycle); empty turns #150 off
      EARLY_TRIGGER_DOCUMENT = var.enable_early_trigger ? "${var.name_prefix}-EarlyTrigger" : ""
      # #316: an Automation this role started (a DRS-launched instance) may attach only that instance
      RECOVERY_ROLE_NAME = "${var.name_prefix}-recovery"
    })
  }

  # The status page discovers deployments by these tags (read-only; see docs/status-page.md). #125: with
  # file_systems they describe the first file system ("default" first); drs-fsxn:registry names the full list.
  tags = merge(local.tags, {
    "drs-fsxn:backend"        = var.name_prefix
    "drs-fsxn:fsx-id"         = local.first_backend.file_system_id
    "drs-fsxn:svm"            = local.first_backend.svm_name
    "drs-fsxn:param-prefix"   = local.first_backend.param_prefix
    "drs-fsxn:automation-doc" = "${var.name_prefix}-AttachLuns" # same name as aws_ssm_document.attach_luns (referencing it would be a cycle)
    "drs-fsxn:ontap-host"     = local.first_backend.status_ontap_host
    # what this deployment's hosts must be launched with: the readiness checks compare against it
    "drs-fsxn:isolated-sg"      = aws_security_group.isolated.id
    "drs-fsxn:recovery-profile" = "${var.name_prefix}-recovery"          # same name as aws_iam_instance_profile.recovery
    "drs-fsxn:post-launch-doc"  = "${var.name_prefix}-PostLaunchTrigger" # same name as aws_ssm_document.post_launch_trigger
    "drs-fsxn:dr-subnet"        = var.dr_subnet_id
    }, local.first_backend.status_ontap_secret_arn != "" ? { "drs-fsxn:status-secret-arn" = local.first_backend.status_ontap_secret_arn } : {},
  local.registry_mode ? { "drs-fsxn:registry" = local.backends_param } : {})

  lifecycle {
    precondition {
      condition     = length(local.input_errors) == 0
      error_message = join("; ", local.input_errors)
    }
  }

  # #125: the role's policy (BackendRegistry, the registry's secrets) before an env that needs it
  depends_on = [aws_cloudwatch_log_group.orchestrator, aws_iam_role_policy_attachment.lambda_vpc, aws_iam_role_policy.lambda]
}
