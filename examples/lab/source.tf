locals {
  # every lab source: upper-case hostname -> hostname as given. The primary (source_hostname) is onboarded by lab-up.sh.
  sources        = { for h in concat([var.source_hostname], var.additional_source_hostnames) : upper(h) => h }
  primary_source = upper(var.source_hostname)

  # Sources on the second file system (secondary_fs_source_hostnames); every other source is on the primary one.
  secondary_hosts = [for h in keys(local.sources) : h if contains([for s in var.secondary_fs_source_hostnames : upper(s)], h)]
  primary_hosts   = [for h in keys(local.sources) : h if !contains(local.secondary_hosts, h)]

  # One entry per FSx for ONTAP file system; the file system, SVM, secret, security group, volumes and orchestrator
  # deployment are all for_each over this map. The secondary prefix starts with name_prefix so the status page
  # discovers its deployment (docs/status-page.md#several-file-systems).
  file_systems = merge(
    { primary = { prefix = var.name_prefix, hosts = local.primary_hosts } },
    length(local.secondary_hosts) > 0 ? { secondary = { prefix = "${var.name_prefix}2", hosts = local.secondary_hosts } } : {},
  )
  # sources -> the file system key they live on
  host_fs = merge([for k, fs in local.file_systems : { for h in fs.hosts : h => k }]...)

  # ONTAP names allow letters, digits and underscores: <host>_data / <host>_log per source. lab_volumes, when set,
  # replaces the volumes of the primary file system only.
  default_volumes = { for h in keys(local.sources) : h => {
    "${replace(lower(h), "-", "_")}_data" = 102400
    "${replace(lower(h), "-", "_")}_log"  = 51200
  } }
  fs_volumes = { for k, fs in local.file_systems : k => (k == "primary" && var.lab_volumes != null ? var.lab_volumes : merge([for h in fs.hosts : local.default_volumes[h]]...)) }
  # flat map for the volume resource: "<fs key>/<volume>"
  lab_volumes = merge([for k, vols in local.fs_volumes : { for v, mb in vols : "${k}/${v}" => { fs = k, name = v, mb = mb } }]...)
}

data "aws_ssm_parameter" "windows_2022" {
  name = "/aws/service/ami-windows-latest/Windows_Server-2022-English-Full-Base"
}

resource "aws_instance" "source" {
  for_each               = local.sources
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
    if ($env:COMPUTERNAME -ne '${each.value}') { Rename-Computer -NewName '${each.value}' -Force -Restart }
    </powershell>
    <persist>false</persist>
  EOT

  tags = {
    Name              = "${var.name_prefix}-${lower(each.key)}-source"
    "drs-fsxn:host"   = each.key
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
