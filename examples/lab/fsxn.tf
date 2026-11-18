resource "random_password" "fsxadmin" {
  length           = 20
  special          = true
  override_special = "#%+=-_"
  min_upper        = 2
  min_lower        = 2
  min_numeric      = 2
}

resource "aws_secretsmanager_secret" "ontap" {
  name                    = "${var.name_prefix}/ontap/fsxadmin"
  description             = "ONTAP credentials used only by the orchestrator Lambda (G-13)"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "ontap" {
  secret_id     = aws_secretsmanager_secret.ontap.id
  secret_string = jsonencode({ username = "fsxadmin", password = random_password.fsxadmin.result })
}

resource "aws_fsx_ontap_file_system" "lab" {
  deployment_type     = "MULTI_AZ_1"
  storage_capacity    = var.fsxn_storage_gb
  throughput_capacity = var.fsxn_throughput_mbps
  subnet_ids          = aws_subnet.private[*].id
  preferred_subnet_id = aws_subnet.private[0].id
  security_group_ids  = [aws_security_group.fsxn.id]
  # Floating management endpoint is only routable via these route tables (G-07).
  route_table_ids    = aws_route_table.private[*].id
  fsx_admin_password = random_password.fsxadmin.result
  tags               = { Name = "${var.name_prefix}-fsxn" }
}

resource "aws_fsx_ontap_storage_virtual_machine" "svm" {
  file_system_id = aws_fsx_ontap_file_system.lab.id
  name           = "svm_drs"
  tags           = { Name = "${var.name_prefix}-svm" }
}

resource "aws_fsx_ontap_volume" "lab" {
  for_each                   = local.lab_volumes
  name                       = each.key
  junction_path              = "/${each.key}" # required by the FSx API for RW volumes, unused for SAN
  size_in_megabytes          = each.value
  storage_virtual_machine_id = aws_fsx_ontap_storage_virtual_machine.svm.id
  ontap_volume_type          = "RW"
  volume_style               = "FLEXVOL"
  storage_efficiency_enabled = true
  snapshot_policy            = "default"
  skip_final_backup          = true
  tiering_policy {
    name = "NONE"
  }
}

locals {
  ontap_management_ip = tolist(aws_fsx_ontap_file_system.lab.endpoints[0].management[0].ip_addresses)[0]
  iscsi_ips           = sort(tolist(aws_fsx_ontap_storage_virtual_machine.svm.endpoints[0].iscsi[0].ip_addresses))
}
