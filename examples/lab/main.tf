# The reusable DR orchestrator. Everything lab-specific (VPC, FSxN, source server) stays in this example.
# One deployment per file system (local.file_systems): one deployment manages one file system.
module "orchestrator" {
  for_each = local.file_systems
  source   = "../../modules/orchestrator"

  name_prefix = each.value.prefix
  environment = var.environment
  # Same tags as the provider default_tags, so the module resources do not drift.
  tags = merge(var.extra_tags, {
    creator = var.creator_tag
    project = "drs-fsxn-iscsi-dr"
  })

  vpc_id                      = aws_vpc.lab.id
  lambda_subnet_ids           = aws_subnet.private[*].id
  dr_subnet_id                = aws_subnet.private[1].id
  recovery_security_group_ids = [aws_security_group.app.id]

  fsxn_security_group_id = aws_security_group.fsxn[each.key].id
  fsxn_management_ip     = local.ontap_management_ip[each.key]
  svm_name               = aws_fsx_ontap_storage_virtual_machine.svm[each.key].name
  ontap_secret_arn       = aws_secretsmanager_secret.ontap[each.key].arn

  # The lab FSxN endpoint presents a self-signed certificate, so TLS verification is off here.
  ontap_verify_tls = false

  # lab-bootstrap.sh and lab-down.sh call the mutating lab_setup, lab_cleanup and lab_release_ladder actions. Lab only.
  enable_lab_actions = true

  drill_ttl_hours = var.drill_ttl_hours
  # #180: locks in the lab stay short so a locked snapshot can never hold up lab-down for long.
  lock_max_hours      = var.lock_max_hours
  verified_warn_hours = 1 # the lab's locks last at most lock_max_hours (3 h)
  drill_qos_max_iops  = var.drill_qos_max_iops
  drill_qos_max_mbps  = var.drill_qos_max_mbps
  alert_email         = var.alert_email

  # Optional hosted status page (off by default), deployed with the primary file system's deployment. It discovers
  # the other deployments by tag. Read-only ONTAP user secret required.
  enable_status_page      = each.key == "primary" && var.enable_status_page
  status_ontap_secret_arn = each.key == "primary" ? var.status_ontap_secret_arn : ""
  status_ontap_host       = each.key == "primary" ? var.status_ontap_host : ""
  fsxn_file_system_id     = aws_fsx_ontap_file_system.lab[each.key].id
}

# #180: the independent copy (optional). Short retention and force_destroy keep the lab deletable; an air-gapped vault
# is opt-in because it outlives lab-down by its minimum retention.
module "backup" {
  count  = var.enable_backup ? 1 : 0
  source = "../../modules/backup"

  name_prefix               = var.name_prefix
  retention_days            = 1
  force_destroy             = true
  air_gapped                = var.backup_air_gapped
  air_gapped_retention_days = 7
  tags = merge(var.extra_tags, {
    creator = var.creator_tag
    project = "drs-fsxn-iscsi-dr"
  })
}
