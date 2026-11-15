output "region" {
  description = "Lab Region."
  value       = var.region
}

output "source_instance_id" {
  description = "Lab source server instance ID."
  value       = aws_instance.source.id
}

output "source_hostname" {
  description = "Lab source server hostname."
  value       = upper(var.source_hostname)
}

output "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area."
  value       = aws_subnet.private[1].id
}

output "isolated_security_group_id" {
  description = "Isolated SG (HTTPS only) to set as the DRS launch template default."
  value       = aws_security_group.isolated.id
}

output "prod_security_group_id" {
  description = "Production SG applied by the orchestrator on confirmed recovery."
  value       = aws_security_group.app.id
}

output "recovery_instance_profile" {
  description = "Instance profile for the DRS launch template."
  value       = aws_iam_instance_profile.recovery.name
}

output "orchestrator_function" {
  description = "Orchestrator Lambda name."
  value       = aws_lambda_function.orchestrator.function_name
}

output "automation_document" {
  description = "SSM Automation document that attaches the LUNs (started by the post-launch trigger)."
  value       = aws_ssm_document.attach_luns.name
}

output "post_launch_document" {
  description = "SSM Command document to register as the DRS post-launch action."
  value       = aws_ssm_document.post_launch_trigger.name
}

output "lab_setup_document" {
  description = "SSM Command document for lab source preparation (MPIO, iSCSI, disks)."
  value       = aws_ssm_document.lab_setup.name
}

output "iscsi_ips" {
  description = "FSxN SVM iSCSI endpoint IPs (one per AZ)."
  value       = local.iscsi_ips
}

output "svm_name" {
  description = "SVM name."
  value       = aws_fsx_ontap_storage_virtual_machine.svm.name
}

output "lab_volumes" {
  description = "FSxN volumes created for the lab LUNs."
  value       = keys(var.lab_volumes)
}

output "param_prefix" {
  description = "SSM Parameter Store prefix for host records (<prefix>/host/<HOST>)."
  value       = local.param_prefix
}

output "alerts_topic_arn" {
  description = "SNS topic for fail-closed and drill alerts."
  value       = aws_sns_topic.alerts.arn
}

output "drs_operator_policy_arn" {
  description = "Attach to identities that start DRS drills/recoveries."
  value       = aws_iam_policy.drs_operator.arn
}

output "prod_subnet_id" {
  description = "Production subnet (AZ-A); target for failback launches."
  value       = aws_subnet.private[0].id
}

output "fsx_file_system_id" {
  description = "FSxN file system ID (status page metrics)."
  value       = aws_fsx_ontap_file_system.lab.id
}

output "drill_security_group_id" {
  description = "Drill iSCSI SG added by the orchestrator to drill instances (status page)."
  value       = aws_security_group.drill_iscsi.id
}
