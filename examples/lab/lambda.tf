data "archive_file" "orchestrator" {
  type        = "zip"
  source_dir  = "${path.module}/../lambda/src"
  output_path = "${path.module}/.build/orchestrator.zip"
  excludes    = ["drs_fsxn/__pycache__"]
}

resource "aws_cloudwatch_log_group" "orchestrator" {
  name              = "/aws/lambda/${var.name_prefix}-orchestrator"
  retention_in_days = 30
}

resource "aws_cloudwatch_log_group" "guest" {
  name              = "/${var.name_prefix}/guest-attach"
  retention_in_days = 30
}

resource "aws_lambda_function" "orchestrator" {
  function_name    = "${var.name_prefix}-orchestrator"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  handler          = "drs_fsxn.handler.lambda_handler"
  filename         = data.archive_file.orchestrator.output_path
  source_code_hash = data.archive_file.orchestrator.output_base64sha256
  # Automation executeScript caps at 600s; keep Lambda below it.
  timeout     = 540
  memory_size = 256

  vpc_config {
    subnet_ids         = aws_subnet.private[*].id
    security_group_ids = [aws_security_group.lambda.id]
  }

  environment {
    variables = {
      ONTAP_HOST                  = local.ontap_management_ip
      ONTAP_SECRET_ARN            = aws_secretsmanager_secret.ontap.arn
      ONTAP_VERIFY_TLS            = "false"
      SVM_NAME                    = aws_fsx_ontap_storage_virtual_machine.svm.name
      PARAM_PREFIX                = local.param_prefix
      QOS_POLICY_NAME             = "drs_drill_qos"
      QOS_MAX_IOPS                = tostring(var.drill_qos_max_iops)
      QOS_MAX_MBPS                = tostring(var.drill_qos_max_mbps)
      DRILL_TTL_HOURS             = tostring(var.drill_ttl_hours)
      ISOLATED_SECURITY_GROUP_IDS = aws_security_group.isolated.id
      DRILL_SECURITY_GROUP_IDS    = join(",", [aws_security_group.isolated.id, aws_security_group.drill_iscsi.id])
      RECOVERY_SECURITY_GROUP_IDS = aws_security_group.app.id
      SNS_TOPIC_ARN               = aws_sns_topic.alerts.arn
      FENCE_WAIT_SECONDS          = "240"
    }
  }

  depends_on = [aws_cloudwatch_log_group.orchestrator, aws_iam_role_policy_attachment.lambda_vpc]
}
