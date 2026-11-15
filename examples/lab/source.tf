data "aws_ssm_parameter" "windows_2022" {
  name = "/aws/service/ami-windows-latest/Windows_Server-2022-English-Full-Base"
}

resource "aws_instance" "source" {
  ami                    = data.aws_ssm_parameter.windows_2022.value
  instance_type          = var.source_instance_type
  subnet_id              = aws_subnet.private[0].id
  vpc_security_group_ids = [aws_security_group.app.id]
  iam_instance_profile   = aws_iam_instance_profile.source.name

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_size = var.source_root_volume_gb
    volume_type = "gp3"
    encrypted   = true
  }

  # Fixed hostname => predictable initial IQN (iqn.1991-05.com.microsoft:<hostname lowercase>).
  user_data = <<-EOT
    <powershell>
    if ($env:COMPUTERNAME -ne '${var.source_hostname}') { Rename-Computer -NewName '${var.source_hostname}' -Force -Restart }
    </powershell>
    <persist>false</persist>
  EOT

  tags = {
    Name              = "${var.name_prefix}-${lower(var.source_hostname)}-source"
    "drs-fsxn:host"   = upper(var.source_hostname)
    "drs-fsxn:source" = "true"
  }

  lifecycle {
    ignore_changes = [ami]
  }
}

# Optional DRS replication template. Staging area in the DR AZ.
resource "aws_drs_replication_configuration_template" "lab" {
  count = var.manage_drs_replication_template ? 1 : 0

  associate_default_security_group        = true
  bandwidth_throttling                    = 0
  create_public_ip                        = false
  data_plane_routing                      = "PRIVATE_IP"
  default_large_staging_disk_type         = "GP3"
  ebs_encryption                          = "DEFAULT"
  replication_server_instance_type        = "t3.medium" # t3.small baseline (~16 MB/s) limited initial sync
  replication_servers_security_groups_ids = []
  staging_area_subnet_id                  = aws_subnet.private[1].id
  use_dedicated_replication_server        = false
  staging_area_tags                       = { project = "drs-fsxn-iscsi-dr" }

  pit_policy {
    enabled            = true
    interval           = 10
    retention_duration = 60
    units              = "MINUTE"
    rule_id            = 1
  }
  pit_policy {
    enabled            = true
    interval           = 1
    retention_duration = 24
    units              = "HOUR"
    rule_id            = 2
  }
  pit_policy {
    enabled            = true
    interval           = 1
    retention_duration = 3
    units              = "DAY"
    rule_id            = 3
  }
}
