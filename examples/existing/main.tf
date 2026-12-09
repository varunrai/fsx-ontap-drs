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
  file_systems           = var.file_systems # #125: instead of the four lines above

  drill_ttl_hours    = var.drill_ttl_hours
  drill_qos_max_iops = var.drill_qos_max_iops
  drill_qos_max_mbps = var.drill_qos_max_mbps
  alert_email        = var.alert_email

  # Optional hosted status page (off by default). Read-only ONTAP user secret required.
  enable_status_page      = var.enable_status_page
  status_ontap_secret_arn = var.status_ontap_secret_arn
  status_ontap_host       = var.status_ontap_host
  fsxn_file_system_id     = var.fsx_file_system_id
}
