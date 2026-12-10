output "region" {
  description = "Lab Region."
  value       = var.region
}

output "vpc_id" {
  description = "Lab VPC ID (lab-down uses it to find the DRS default replication/conversion security groups)."
  value       = aws_vpc.lab.id
}

output "source_instance_id" {
  description = "Lab source server instance ID."
  value       = aws_instance.source[local.primary_source].id
}

output "source_hostname" {
  description = "Lab source server hostname."
  value       = upper(var.source_hostname)
}

output "sources" {
  description = "Every lab source server: upper-case hostname -> instance ID (the primary is source_hostname)."
  value       = { for h, i in aws_instance.source : h => i.id }
}

output "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area."
  value       = aws_subnet.private[1].id
}

output "isolated_security_group_id" {
  description = "Isolated SG (HTTPS only) to set as the DRS launch template default."
  value       = module.orchestrator.isolated_security_group_id
}

output "prod_security_group_id" {
  description = "Production SG applied by the orchestrator on confirmed recovery."
  value       = aws_security_group.app.id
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

output "lab_setup_document" {
  description = "SSM Command document for lab source preparation (MPIO, iSCSI, disks)."
  value       = aws_ssm_document.lab_setup.name
}

output "iscsi_ips" {
  description = "FSxN SVM iSCSI endpoint IPs (one per AZ)."
  value       = local.iscsi_ips["primary"]
}

output "svm_name" {
  description = "SVM name."
  value       = aws_fsx_ontap_storage_virtual_machine.svm["primary"].name
}

output "lab_volumes" {
  description = "FSxN volumes created for the lab LUNs."
  value       = [for v in values(local.lab_volumes) : v.name]
}

output "param_prefix" {
  description = "Deployment SSM prefix: the backend registry (<prefix>/backends), disk reports and the primary file system's host records (<prefix>/host/<HOST>)."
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

output "prod_subnet_id" {
  description = "Production subnet (AZ-A); target for failback launches."
  value       = aws_subnet.private[0].id
}

output "fsx_file_system_id" {
  description = "FSxN file system ID (status page metrics)."
  value       = aws_fsx_ontap_file_system.lab["primary"].id
}

output "drill_security_group_id" {
  description = "Drill iSCSI SG added by the orchestrator to drill instances (status page)."
  value       = module.orchestrator.drill_security_group_id
}

output "status_page_url" {
  description = "Hosted status page URL (phase 1: unauthenticated, data always redacted). null unless enable_status_page is true."
  value       = module.orchestrator.status_page_url
}

output "host_backends" {
  description = "Per lab source: its file system's registry name (backend), the one orchestrator Lambda, the SSM prefix of its host records, file system and iSCSI endpoints. The lab scripts send backend with every request the Lambda cannot route by host (#125)."
  value = { for h, k in local.host_fs : h => { # k: the host's backend (SVM) key; its file system is local.backends[k].fs
    backend                    = local.registry_name[k]
    function                   = module.orchestrator.orchestrator_function
    param_prefix               = module.orchestrator.backends[local.registry_name[k]].param_prefix
    fsx_file_system_id         = aws_fsx_ontap_file_system.lab[local.backends[k].fs].id
    svm_name                   = aws_fsx_ontap_storage_virtual_machine.svm[k].name
    iscsi_ips                  = local.iscsi_ips[k]
    post_launch_document       = module.orchestrator.post_launch_document
    source_boot_login_document = module.orchestrator.source_boot_login_document
    isolated_security_group_id = module.orchestrator.isolated_security_group_id
    recovery_instance_profile  = module.orchestrator.recovery_instance_profile
  } }
}

output "backends" {
  description = "The orchestrator's backend registry (#125), by name: SSM prefix of the host records, file system id and SVM. lab-down.sh and the local status page work per entry."
  value       = module.orchestrator.backends
}

output "fsx_file_system_ids" {
  description = "Every lab FSxN file system ID, by key (primary, then the additional_file_systems names)."
  value       = { for k, fs in aws_fsx_ontap_file_system.lab : k => fs.id }
}

output "lock_max_hours" {
  description = "Longest snapshot lock in the lab (#180); lab-down.sh waits at most this long for a lock."
  value       = var.lock_max_hours
}

output "backup_vault_name" {
  description = "Standard AWS Backup vault of the lab (null without enable_backup); scripts/backup-restore-test.sh reads it."
  value       = var.enable_backup ? module.backup[0].vault_name : null
}

output "backup_restore_role_arn" {
  description = "IAM role for AWS Backup restores (null without enable_backup)."
  value       = var.enable_backup ? module.backup[0].restore_role_arn : null
}
