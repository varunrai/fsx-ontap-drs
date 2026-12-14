# The reusable DR orchestrator. Everything lab-specific (VPC, FSxN, source server) stays in this example.
# One orchestrator for every lab file system (#125): file_systems is its backend registry, keyed by registry name.
module "orchestrator" {
  source = "../../modules/orchestrator"

  name_prefix = var.name_prefix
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

  # One entry per SVM (local.backends): each file system's own SVM, which adds the rules to that file system's FSxN
  # security group, and each additional_svms entry on the primary file system, which shares that group (#238).
  # The hosted status page needs a read-only ONTAP user on every entry: status_ontap_* for the primary,
  # additional_status_ontap for the others.
  file_systems = { for k, b in local.backends : local.registry_name[k] => {
    management_ip     = local.ontap_management_ip[b.fs]
    svm_name          = aws_fsx_ontap_storage_virtual_machine.svm[k].name
    ontap_secret_arn  = aws_secretsmanager_secret.ontap[b.fs].arn
    security_group_id = aws_security_group.fsxn[b.fs].id
    file_system_id    = aws_fsx_ontap_file_system.lab[b.fs].id
    # #238: a second SVM shares its file system's security group; that file system's own entry adds the rules
    manage_security_group_rules = b.fs == k
    status_ontap_secret_arn     = k == "primary" ? var.status_ontap_secret_arn : try(var.additional_status_ontap[k].secret_arn, "")
    status_ontap_host           = k == "primary" ? var.status_ontap_host : try(var.additional_status_ontap[k].host, "")
  } }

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

  # Optional hosted status page (off by default); it shows every file system of the registry.
  enable_status_page = var.enable_status_page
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
  alert_failed_jobs         = true # #328: failed backup and copy jobs, on the orchestrator's topic
  alert_topic_arn           = module.orchestrator.sns_topic_arn
  tags = merge(var.extra_tags, {
    creator = var.creator_tag
    project = "drs-fsxn-iscsi-dr"
  })
}
