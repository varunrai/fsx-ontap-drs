output "orchestrator_function" {
  description = "Orchestrator Lambda name."
  value       = aws_lambda_function.orchestrator.function_name
}

output "param_prefix" {
  description = "SSM Parameter Store prefix for host records (<prefix>/host/<HOST>)."
  value       = local.param_prefix
}

output "post_launch_document" {
  description = "SSM Command document to register as the DRS post-launch action."
  value       = aws_ssm_document.post_launch_trigger.name
}

output "source_boot_login_document" {
  description = "SSM Command document that converts a source to boot login (onboard.sh --boot-login, #153)."
  value       = aws_ssm_document.source_boot_login.name
}

output "early_trigger_document" {
  description = "SSM Automation document the orchestrator starts for a DRS launch as soon as it runs (#150)."
  value       = aws_ssm_document.early_trigger.name
}

output "attach_luns_document" {
  description = "SSM Automation document that attaches the LUNs (started by the post-launch trigger)."
  value       = aws_ssm_document.attach_luns.name
}

output "isolated_security_group_id" {
  description = "Isolated SG (HTTPS only) to set as the DRS launch template default."
  value       = aws_security_group.isolated.id
}

output "drill_security_group_id" {
  description = "Drill iSCSI SG added by the orchestrator to drill instances (status page)."
  value       = aws_security_group.drill_iscsi.id
}

output "recovery_instance_profile" {
  description = "Instance profile for the DRS launch template."
  value       = aws_iam_instance_profile.recovery.name
}

output "drs_operator_policy_arn" {
  description = "Attach to identities that start DRS drills/recoveries."
  value       = aws_iam_policy.drs_operator.arn
}

output "sns_topic_arn" {
  description = "SNS topic for fail-closed and drill alerts."
  value       = aws_sns_topic.alerts.arn
}

output "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area (pass-through of the input)."
  value       = var.dr_subnet_id
}

output "disk_report_policy_json" {
  description = "IAM policy JSON that lets a source server publish its status-page disk report (<prefix>/disks/*). Attach it to the source servers' instance role."
  value       = data.aws_iam_policy_document.disk_report.json
}

output "status_page_url" {
  description = "Hosted status page Function URL (phase 1: unauthenticated, data always redacted). null when enable_status_page is false."
  value       = var.enable_status_page ? aws_lambda_function_url.status[0].function_url : null
}

output "lock_max_hours" {
  description = "Longest snapshot lock the orchestrator may set (#180); scripts check against it."
  value       = var.lock_max_hours
}

output "backends" {
  description = "The file systems this orchestrator serves (#125), by name: SSM prefix of their host records, file system id, SVM and FSxN security group. The single form is the one backend \"default\"."
  value = {
    for k, b in local.backends : k => {
      param_prefix = b.param_prefix, file_system_id = b.file_system_id, svm_name = b.svm_name, security_group_id = b.security_group_id
    }
  }
}

output "guest_preamble" {
  description = "PowerShell lines that install the current guest library (src/guest/FsxnDr.ps1) and load it. Prepend them to the runCommand of any other SSM Command document that uses the library (the lab's LabSetup does), so it never runs a stale copy."
  value       = local.guest_preamble
}
