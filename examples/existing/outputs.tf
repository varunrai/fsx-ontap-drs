# Same output names as examples/lab, so scripts/common.sh works with TF_DIR=examples/existing.
# Lab-only outputs (source_instance_id, source_hostname, iscsi_ips, lab_setup_document, lab_volumes,
# prod_subnet_id) are intentionally absent; scripts take those as arguments.

output "region" {
  description = "Region."
  value       = var.region
}

output "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area."
  value       = module.orchestrator.dr_subnet_id
}

output "isolated_security_group_id" {
  description = "Isolated SG (HTTPS only) to set as the DRS launch template default."
  value       = module.orchestrator.isolated_security_group_id
}

output "prod_security_group_id" {
  description = "First production SG applied by the orchestrator on confirmed recovery."
  value       = var.recovery_security_group_ids[0]
}

output "recovery_instance_profile" {
  description = "Instance profile for the DRS launch template."
  value       = module.orchestrator.recovery_instance_profile
}

output "orchestrator_function" {
  description = "Orchestrator Lambda name."
  value       = module.orchestrator.orchestrator_function
}

output "automation_document" {
  description = "SSM Automation document that attaches the LUNs (started by the post-launch trigger)."
  value       = module.orchestrator.attach_luns_document
}

output "post_launch_document" {
  description = "SSM Command document to register as the DRS post-launch action."
  value       = module.orchestrator.post_launch_document
}

output "source_boot_login_document" {
  description = "SSM Command document that converts a source to boot login (onboard.sh --boot-login)."
  value       = module.orchestrator.source_boot_login_document
}

output "svm_name" {
  description = "SVM name."
  value       = var.svm_name
}

output "param_prefix" {
  description = "SSM Parameter Store prefix for host records (<prefix>/host/<HOST>)."
  value       = module.orchestrator.param_prefix
}

output "alerts_topic_arn" {
  description = "SNS topic for fail-closed and drill alerts."
  value       = module.orchestrator.sns_topic_arn
}

output "drs_operator_policy_arn" {
  description = "Attach to identities that start DRS drills/recoveries."
  value       = module.orchestrator.drs_operator_policy_arn
}

output "fsx_file_system_id" {
  description = "FSxN file system ID (status page metrics); empty unless fsx_file_system_id is set."
  value       = var.fsx_file_system_id
}

output "drill_security_group_id" {
  description = "Drill iSCSI SG added by the orchestrator to drill instances (status page)."
  value       = module.orchestrator.drill_security_group_id
}

output "disk_report_policy_json" {
  description = "IAM policy JSON that lets a source server publish its status-page disk report. Attach it to the source servers' instance role."
  value       = module.orchestrator.disk_report_policy_json
}

output "status_page_url" {
  description = "Hosted status page URL (phase 1: unauthenticated, data always redacted). null unless enable_status_page is true."
  value       = module.orchestrator.status_page_url
}

output "backends" {
  description = "The file systems the orchestrator serves (#125): SSM prefix, file system id and SVM, by registry name."
  value       = module.orchestrator.backends
}

# #312: the longest lock the orchestrator sets (lab-down.sh and the status page read it)
output "lock_max_hours" {
  value = module.orchestrator.lock_max_hours
}

output "backup_vault_name" {
  description = "Standard AWS Backup vault (null without enable_backup); scripts/backup-restore-test.sh reads it."
  value       = var.enable_backup ? module.backup[0].vault_name : null
}

output "backup_restore_role_arn" {
  description = "IAM role for AWS Backup restores (null without enable_backup); scripts/backup-restore-test.sh reads it."
  value       = var.enable_backup ? module.backup[0].restore_role_arn : null
}

output "backup_failed_jobs_rule" {
  description = "EventBridge rule that sends failed backup and copy jobs to the alert topic (null without enable_backup)."
  value       = var.enable_backup ? module.backup[0].failed_jobs_rule_name : null
}
