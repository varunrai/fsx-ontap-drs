# The reusable DR orchestrator. Everything lab-specific (VPC, FSxN, source server) stays in this example.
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

  fsxn_security_group_id = aws_security_group.fsxn.id
  fsxn_management_ip     = local.ontap_management_ip
  svm_name               = aws_fsx_ontap_storage_virtual_machine.svm.name
  ontap_secret_arn       = aws_secretsmanager_secret.ontap.arn

  # The lab FSxN endpoint presents a self-signed certificate, so TLS verification is off here.
  ontap_verify_tls = false

  # lab-bootstrap.sh and lab-down.sh call the mutating lab_setup and lab_cleanup actions. Lab only.
  enable_lab_actions = true

  drill_ttl_hours    = var.drill_ttl_hours
  drill_qos_max_iops = var.drill_qos_max_iops
  drill_qos_max_mbps = var.drill_qos_max_mbps
  alert_email        = var.alert_email

  # Optional hosted status page (off by default). Read-only ONTAP user secret required.
  enable_status_page      = var.enable_status_page
  status_ontap_secret_arn = var.status_ontap_secret_arn
  status_ontap_host       = var.status_ontap_host
  fsxn_file_system_id     = aws_fsx_ontap_file_system.lab.id
}
