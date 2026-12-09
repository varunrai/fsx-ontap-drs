# Optional hosted status page: a read-only Lambda behind a Function URL (see status-page/). Everything here
# is gated by var.enable_status_page. Handler, collector and redaction live in status-page/; the ONTAP
# client is the orchestrator's (shipped at the zip root as ontap.py, which aws_boto.py imports).

locals {
  status_src_dir   = "${path.module}/../../status-page"
  status_web_files = var.enable_status_page ? fileset("${path.module}/../../status-page/web", "*") : toset([])
  status_py_files = {
    "lambda_handler.py" = "${path.module}/../../status-page/lambda_handler.py"
    "collector.py"      = "${path.module}/../../status-page/collector.py"
    "aws_boto.py"       = "${path.module}/../../status-page/aws_boto.py"
    "redact.py"         = "${path.module}/../../status-page/redact.py"
    "readiness.py"      = "${path.module}/../../status-page/readiness.py"
    "backends.py"       = "${path.module}/../../status-page/backends.py"
    "ontap.py"          = "${path.module}/../../src/orchestrator/drs_fsxn/ontap.py"
  }
}

# Zip layout: lambda_handler.py collector.py aws_boto.py redact.py readiness.py backends.py ontap.py web/<static files>
data "archive_file" "status" {
  count       = var.enable_status_page ? 1 : 0
  type        = "zip"
  output_path = "${path.module}/.build/status-page.zip"

  dynamic "source" {
    for_each = local.status_py_files
    content {
      filename = source.key
      content  = file(source.value)
    }
  }

  dynamic "source" {
    for_each = local.status_web_files
    content {
      filename = "web/${source.value}"
      content  = file("${local.status_src_dir}/web/${source.value}")
    }
  }
}

resource "aws_cloudwatch_log_group" "status" {
  count             = var.enable_status_page ? 1 : 0
  name              = "/aws/lambda/${var.name_prefix}-status"
  retention_in_days = 30
  tags              = local.tags
}

resource "aws_lambda_function" "status" {
  count            = var.enable_status_page ? 1 : 0
  function_name    = "${var.name_prefix}-status"
  role             = aws_iam_role.status[0].arn
  runtime          = "python3.12"
  handler          = "lambda_handler.lambda_handler"
  filename         = data.archive_file.status[0].output_path
  source_code_hash = data.archive_file.status[0].output_base64sha256
  # The ONTAP read can wait up to ~40 s in the worst case (connect wait plus retries); stay above it.
  timeout     = 60
  memory_size = 256
  # Caps what the unauthenticated page can cost or load.
  reserved_concurrent_executions = var.status_page_concurrency

  # Same subnets and security group as the orchestrator (that SG already reaches FSxN on 443 and the AWS APIs).
  vpc_config {
    subnet_ids         = var.lambda_subnet_ids
    security_group_ids = [aws_security_group.lambda.id]
  }

  environment {
    variables = {
      STATUS_CONFIG = jsonencode({
        region        = local.region
        fsxId         = var.fsxn_file_system_id
        backendName   = var.name_prefix
        svm           = var.svm_name
        paramPrefix   = local.param_prefix
        automationDoc = aws_ssm_document.attach_luns.name
        # readiness checks: the launch settings onboarding configures, and thresholds
        drSubnetId         = var.dr_subnet_id
        recoveryProfile    = aws_iam_instance_profile.recovery.name
        postLaunchDoc      = aws_ssm_document.post_launch_trigger.name
        drillMaxAgeDays    = var.status_drill_max_age_days
        progressStaleHours = var.status_progress_stale_hours
        # (#180) restore point checks; the verified window is the drill sweep's, clipped the same way: never wider
        # than half the verified lock, or every fresh mark would warn (#222)
        ladderStaleHours     = var.status_ladder_stale_hours
        verifiedWarnHours    = min(var.verified_warn_hours, min(var.verified_lock_hours, var.lock_max_hours) / 2)
        backupTestMaxAgeDays = var.status_backup_test_max_age_days
        readinessTtl         = var.status_readiness_ttl_seconds
        discover             = true
        discoveryPrefix      = var.status_discovery_name_prefix
        securityGroups = {
          isolated = [aws_security_group.isolated.id]
          drill    = [aws_security_group.drill_iscsi.id]
          prod     = var.recovery_security_group_ids
        }
      })
      ONTAP_HOST              = var.status_ontap_host != "" ? var.status_ontap_host : var.fsxn_management_ip
      ONTAP_VERIFY_TLS        = tostring(var.ontap_verify_tls)
      STATUS_ONTAP_SECRET_ARN = var.status_ontap_secret_arn
      STATUS_CACHE_SECONDS    = tostring(var.status_cache_seconds)
    }
  }

  tags = local.tags

  lifecycle {
    precondition {
      condition     = var.status_ontap_secret_arn != ""
      error_message = "status_ontap_secret_arn must be set (a read-only ONTAP user's secret) when enable_status_page is true."
    }
    precondition {
      condition     = var.fsxn_file_system_id != ""
      error_message = "fsxn_file_system_id must be set when enable_status_page is true."
    }
  }

  depends_on = [aws_cloudwatch_log_group.status, aws_iam_role_policy_attachment.status_vpc]
}

# PHASE 1 ONLY: authorization_type = "NONE" makes the page publicly reachable without authentication.
# This is acceptable only because every value the Lambda returns is redacted and it is read-only and
# concurrency-capped. Phase 2 replaces this with token authentication; do not rely on NONE long term.
resource "aws_lambda_function_url" "status" {
  count              = var.enable_status_page ? 1 : 0
  function_name      = aws_lambda_function.status[0].function_name
  authorization_type = "NONE"
}

# A NONE Function URL still needs resource-policy permissions to be invocable.
resource "aws_lambda_permission" "status_url" {
  count                  = var.enable_status_page ? 1 : 0
  statement_id           = "AllowPublicFunctionUrl"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.status[0].function_name
  principal              = "*"
  function_url_auth_type = "NONE"
}

resource "aws_lambda_permission" "status_url_invoke" {
  count                    = var.enable_status_page ? 1 : 0
  statement_id             = "AllowInvokeViaFunctionUrl"
  action                   = "lambda:InvokeFunction"
  function_name            = aws_lambda_function.status[0].function_name
  principal                = "*"
  invoked_via_function_url = true
}
