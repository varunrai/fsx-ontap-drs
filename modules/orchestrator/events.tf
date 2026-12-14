resource "aws_sns_topic" "alerts" {
  name = "${var.name_prefix}-alerts"
  tags = local.tags
}

# #328: the topic's default policy, plus EventBridge rules of this account (modules/backup sends failed backup and
# copy jobs here). The default statement keeps what the account could do before: publish (CloudWatch alarms),
# subscribe and manage the topic.
data "aws_iam_policy_document" "alerts_topic" {
  statement {
    sid = "AccountDefault"
    actions = ["SNS:GetTopicAttributes", "SNS:SetTopicAttributes", "SNS:AddPermission", "SNS:RemovePermission",
    "SNS:DeleteTopic", "SNS:Subscribe", "SNS:ListSubscriptionsByTopic", "SNS:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "AWS"
      identifiers = ["*"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceOwner"
      values   = [local.account_id]
    }
  }
  statement {
    sid       = "EventBridgeRulesOfThisAccount"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_sns_topic_policy" "alerts" {
  arn    = aws_sns_topic.alerts.arn
  policy = data.aws_iam_policy_document.alerts_topic.json
}

resource "aws_sns_topic_subscription" "email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# G-14: teardown drill clones when any instance terminates. The Lambda is a no-op unless
# drl_<instance> resources exist, so no tag filter is required (EventBridge cannot filter on tags).
resource "aws_cloudwatch_event_rule" "instance_terminated" {
  name        = "${var.name_prefix}-instance-terminated"
  description = "Teardown FSxN drill clones for terminated DRS drill instances"
  event_pattern = jsonencode({
    source        = ["aws.ec2"]
    "detail-type" = ["EC2 Instance State-change Notification"]
    detail        = { state = ["terminated"] }
  })
  tags = local.tags
}

resource "aws_cloudwatch_event_target" "instance_terminated" {
  rule = aws_cloudwatch_event_rule.instance_terminated.name
  arn  = aws_lambda_function.orchestrator.arn
}

# #150: a DRS launch is running; the Lambda starts the EarlyTrigger Automation for isolated DRS launches only.
resource "aws_cloudwatch_event_rule" "instance_running" {
  count       = var.enable_early_trigger ? 1 : 0
  name        = "${var.name_prefix}-instance-running"
  description = "Start the FSxN attach for a DRS launch without waiting for DRS's post-launch action"
  event_pattern = jsonencode({
    source        = ["aws.ec2"]
    "detail-type" = ["EC2 Instance State-change Notification"]
    detail        = { state = ["running"] }
  })
  tags = local.tags
}

resource "aws_cloudwatch_event_target" "instance_running" {
  count = var.enable_early_trigger ? 1 : 0
  rule  = aws_cloudwatch_event_rule.instance_running[0].name
  arn   = aws_lambda_function.orchestrator.arn
}

resource "aws_cloudwatch_event_rule" "sweep" {
  name                = "${var.name_prefix}-drill-sweep"
  description         = "Daily sweep of orphaned/expired FSxN drill clones"
  schedule_expression = "rate(1 day)"
  tags                = local.tags
}

resource "aws_cloudwatch_event_target" "sweep" {
  rule  = aws_cloudwatch_event_rule.sweep.name
  arn   = aws_lambda_function.orchestrator.arn
  input = jsonencode({ action = "sweep" })
}

# #180: hourly snapshot-growth check; a jump freezes the host's verified-good restore point and alerts.
resource "aws_cloudwatch_event_rule" "ladder_check" {
  name                = "${var.name_prefix}-ladder-check"
  description         = "Hourly snapshot growth check of the protected FSxN volumes (anomaly freeze, #180)"
  schedule_expression = "rate(1 hour)"
  tags                = local.tags
}

resource "aws_cloudwatch_event_target" "ladder_check" {
  rule  = aws_cloudwatch_event_rule.ladder_check.name
  arn   = aws_lambda_function.orchestrator.arn
  input = jsonencode({ action = "ladder_check" })
}

resource "aws_lambda_permission" "events" {
  for_each = merge({
    terminated   = aws_cloudwatch_event_rule.instance_terminated.arn
    sweep        = aws_cloudwatch_event_rule.sweep.arn
    ladder_check = aws_cloudwatch_event_rule.ladder_check.arn
  }, var.enable_early_trigger ? { running = aws_cloudwatch_event_rule.instance_running[0].arn } : {})
  statement_id  = "events-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.orchestrator.function_name
  principal     = "events.amazonaws.com"
  source_arn    = each.value
}

resource "aws_cloudwatch_metric_alarm" "orchestrator_errors" {
  alarm_name          = "${var.name_prefix}-orchestrator-errors"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.orchestrator.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
  tags                = local.tags
}
