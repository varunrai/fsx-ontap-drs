# One FSx for ONTAP file system per entry of local.file_systems (source.tf): "primary" always, one more per additional_file_systems entry. Each has its own SVM, ONTAP admin secret and security group; the one orchestrator
# (main.tf) serves them all through its backend registry (#125). They share the VPC, subnets and route tables.

resource "random_password" "fsxadmin" {
  for_each         = local.file_systems
  length           = 20
  special          = true
  override_special = "#%+=-_"
  min_upper        = 2
  min_lower        = 2
  min_numeric      = 2
}

resource "aws_secretsmanager_secret" "ontap" {
  for_each                = local.file_systems
  name                    = "${each.value.prefix}/ontap/fsxadmin"
  description             = "ONTAP credentials used only by the orchestrator Lambda (G-13)"
  recovery_window_in_days = 0
}

resource "aws_secretsmanager_secret_version" "ontap" {
  for_each      = local.file_systems
  secret_id     = aws_secretsmanager_secret.ontap[each.key].id
  secret_string = jsonencode({ username = "fsxadmin", password = random_password.fsxadmin[each.key].result })
}

resource "aws_fsx_ontap_file_system" "lab" {
  for_each            = local.file_systems
  deployment_type     = "MULTI_AZ_1"
  storage_capacity    = var.fsxn_storage_gb
  throughput_capacity = var.fsxn_throughput_mbps
  subnet_ids          = aws_subnet.private[*].id
  preferred_subnet_id = aws_subnet.private[0].id
  security_group_ids  = [aws_security_group.fsxn[each.key].id]
  # Floating management endpoint is only routable via these route tables (G-07).
  route_table_ids    = aws_route_table.private[*].id
  fsx_admin_password = random_password.fsxadmin[each.key].result
  tags               = { Name = "${each.value.prefix}-fsxn" }
}

# One SVM per local.backends entry: each file system's own (same key) and each additional_svms entry (#238).
resource "aws_fsx_ontap_storage_virtual_machine" "svm" {
  for_each       = local.backends
  file_system_id = aws_fsx_ontap_file_system.lab[each.value.fs].id
  name           = each.value.svm_name
  tags           = { Name = each.value.fs == each.key ? "${local.file_systems[each.key].prefix}-svm" : "${local.file_systems[each.value.fs].prefix}-svm-${each.key}" }
}

resource "aws_fsx_ontap_volume" "lab" {
  for_each                   = local.lab_volumes
  name                       = each.value.name
  junction_path              = "/${each.value.name}" # required by the FSx API for RW volumes, unused for SAN
  size_in_megabytes          = each.value.mb
  storage_virtual_machine_id = aws_fsx_ontap_storage_virtual_machine.svm[each.value.svm].id
  ontap_volume_type          = "RW"
  volume_style               = "FLEXVOL"
  storage_efficiency_enabled = true
  snapshot_policy            = "default"
  skip_final_backup          = true
  tiering_policy {
    name = "NONE"
  }
  # #180: every lab volume belongs to a protected host; the AWS Backup plan (enable_backup) selects on this tag, and
  # declaring it here keeps a re-apply from removing the tag onboard.sh sets.
  tags = { "drs-fsxn:protect" = "true" }

  lifecycle {
    # #180: ensure_ladder moves the volume to the locked ladder policy (or "none" under a consistency group);
    # a re-apply (lab-up resumes with apply) must not put "default" back and stop the restore points.
    ignore_changes = [snapshot_policy]
  }
}

locals {
  ontap_management_ip = { for k, fs in aws_fsx_ontap_file_system.lab : k => tolist(fs.endpoints[0].management[0].ip_addresses)[0] }
  iscsi_ips           = { for k, svm in aws_fsx_ontap_storage_virtual_machine.svm : k => sort(tolist(svm.endpoints[0].iscsi[0].ip_addresses)) }
}
