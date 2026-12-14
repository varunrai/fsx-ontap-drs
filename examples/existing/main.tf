# DR orchestrator on top of EXISTING infrastructure: your VPC, FSxN file system, SVM and ONTAP secret.
# Nothing here creates a VPC, FSxN or source server; only the orchestrator module is deployed.
#
# Prerequisites (verify before apply):
#   1. AWS Elastic Disaster Recovery (DRS) is initialised in var.region and an account-level
#      replication configuration template exists.
#   2. The FSxN file system is Multi-AZ.
#   3. The FSxN RouteTableIds include the route tables of every Lambda subnet. The ONTAP management
#      endpoint is a floating IP routed through those route tables; if the Lambda subnets' route
#      tables are not listed, the Lambda cannot reach it.
#   4. The FSxN security group needs nothing beyond the rules this module adds: TCP 3260 from the
#      drill-iSCSI SG, TCP 3260 from each recovery SG (see create_recovery_iscsi_rules below) and
#      TCP 443 from the Lambda SG.
#   5. The Secrets Manager secret (var.ontap_secret_arn) holds ONTAP credentials as a JSON string with
#      exactly the keys "username" and "password" (the Lambda reads secret["username"] and
#      secret["password"] and uses them for ONTAP REST basic auth).
#   6. The Lambda subnets have egress to the AWS APIs (NAT gateway or VPC endpoints).
#
# create_recovery_iscsi_rules: keep true (default) when the FSxN security group has no TCP 3260
# ingress from the production (recovery) security groups yet; the module then creates it. Set false
# when that rule already exists (otherwise apply fails with a duplicate-permission error), or remove
# or import the existing rule instead.
module "orchestrator" {
  source = "../../modules/orchestrator"

  name_prefix = var.name_prefix
  environment = var.environment
  # Same tags as the provider default_tags, so the module resources do not drift.
  tags = merge(var.tags, {
    project = "drs-fsxn-iscsi-dr"
  })

  vpc_id                      = var.vpc_id
  lambda_subnet_ids           = var.lambda_subnet_ids
  dr_subnet_id                = var.dr_subnet_id
  recovery_security_group_ids = var.recovery_security_group_ids
  create_recovery_iscsi_rules = var.create_recovery_iscsi_rules

  fsxn_security_group_id = var.fsxn_security_group_id
  fsxn_management_ip     = var.fsxn_management_ip
  svm_name               = var.svm_name
  ontap_secret_arn       = var.ontap_secret_arn
  ontap_verify_tls       = var.ontap_verify_tls
  secret_kms_key_arns    = var.secret_kms_key_arns # #315: only for secrets on a customer managed key
  file_systems           = var.file_systems        # #125: instead of the four lines above
  primary_file_system    = var.primary_file_system # #314: with file_systems and no "default" entry

  drill_ttl_hours    = var.drill_ttl_hours
  drill_qos_max_iops = var.drill_qos_max_iops
  drill_qos_max_mbps = var.drill_qos_max_mbps
  alert_email        = var.alert_email

  # Optional hosted status page (off by default). Read-only ONTAP user secret required.
  enable_status_page      = var.enable_status_page
  status_ontap_secret_arn = var.status_ontap_secret_arn
  status_ontap_host       = var.status_ontap_host
  fsxn_file_system_id     = var.fsx_file_system_id

  # #312: locked restore points, the anomaly check and the early trigger
  lock_max_hours       = var.lock_max_hours
  verified_lock_hours  = var.verified_lock_hours
  verified_warn_hours  = var.verified_warn_hours
  anomaly_growth_pct   = var.anomaly_growth_pct
  enable_early_trigger = var.enable_early_trigger

  # #312: status page discovery, load limits and readiness thresholds
  status_discovery_name_prefix    = var.status_discovery_name_prefix
  status_discovery_secret_arns    = var.status_discovery_secret_arns
  status_cache_seconds            = var.status_cache_seconds
  status_page_concurrency         = var.status_page_concurrency
  status_drill_max_age_days       = var.status_drill_max_age_days
  status_progress_stale_hours     = var.status_progress_stale_hours
  status_ladder_stale_hours       = var.status_ladder_stale_hours
  status_backup_test_max_age_days = var.status_backup_test_max_age_days
  status_readiness_ttl_seconds    = var.status_readiness_ttl_seconds
}

# #328: the AWS Backup copy of the protected volumes (optional); failed jobs alert on the orchestrator's topic
module "backup" {
  count  = var.enable_backup ? 1 : 0
  source = "../../modules/backup"

  name_prefix               = var.name_prefix
  schedule                  = var.backup_schedule
  retention_days            = var.backup_retention_days
  air_gapped                = var.backup_air_gapped
  air_gapped_retention_days = var.backup_air_gapped_retention_days
  copy_to_vault_arn         = var.backup_copy_to_vault_arn
  copy_retention_days       = var.backup_copy_retention_days
  alert_failed_jobs         = true
  alert_topic_arn           = module.orchestrator.sns_topic_arn
  tags = merge(var.tags, {
    project = "drs-fsxn-iscsi-dr"
  })
}
