locals {
  # every lab source: upper-case hostname -> hostname as given. The primary (source_hostname) is onboarded by lab-up.sh.
  sources        = { for h in concat([var.source_hostname], var.additional_source_hostnames, flatten(values(var.additional_file_systems)), flatten(values(var.additional_svms))) : upper(h) => h }
  primary_source = upper(var.source_hostname)

  # One entry per FSx for ONTAP file system; the file system, SVM, secret, security group and volumes are all
  # for_each over this map. "primary" always holds source_hostname and additional_source_hostnames; each
  # additional_file_systems entry adds one. prefix only names the lab's own AWS resources (security group, secret,
  # tags): the one orchestrator serves every file system (#125) and gives each its SSM prefix.
  extra_fs_names = sort(keys(var.additional_file_systems))
  file_systems = merge(
    { primary = { prefix = var.name_prefix, hosts = [for h in concat([var.source_hostname], var.additional_source_hostnames) : upper(h)] } },
    # #313: named after the key, so adding a file system never renames another (a renamed security group replaces its
    # FSx file system); additional_file_system_prefixes keeps the old position-based names of a lab deployed earlier
    { for k in local.extra_fs_names : k => { prefix = lookup(var.additional_file_system_prefixes, k, "${var.name_prefix}-${k}"), hosts = [for h in var.additional_file_systems[k] : upper(h)] } },
  )
  # One entry per SVM, which is one entry in the orchestrator's backend registry: each file system's own SVM (same key
  # as the file system, ONTAP name svm_drs) and each additional_svms entry (#238: a second SVM svm_<name> on the
  # primary file system, sharing its admin secret and security group). The SVM and volume resources are for_each over
  # this map; fs is the file system it lives on.
  backends = merge(
    { for k, fs in local.file_systems : k => { fs = k, svm_name = "svm_drs", hosts = fs.hosts } },
    { for k in sort(keys(var.additional_svms)) : k => { fs = "primary", svm_name = "svm_${k}", hosts = [for h in var.additional_svms[k] : upper(h)] } },
  )
  # The name each SVM has in the orchestrator's backend registry: the primary file system's own SVM is "default", so
  # it keeps the deployment prefix /<name_prefix>; any other keeps its own name (/<name_prefix>-<name>).
  registry_name = { for k in keys(local.backends) : k => (k == "primary" ? "default" : k) }
  # sources -> the backend (SVM) key they live on
  host_fs = merge([for k, b in local.backends : { for h in b.hosts : h => k }]...)

  # ONTAP names allow letters, digits and underscores: one volume <host>_data per source holding both LUNs (DATA 50 GB,
  # LOGS 20 GB). #196: locked snapshots need the host's LUNs in one volume, outside any consistency group.
  # lab_volumes, when set, replaces the volumes of the primary file system's own SVM only.
  default_volumes = { for h in keys(local.sources) : h => {
    "${replace(lower(h), "-", "_")}_data" = 153600
  } }
  fs_volumes = { for k, b in local.backends : k => (k == "primary" && var.lab_volumes != null ? var.lab_volumes : merge([for h in b.hosts : local.default_volumes[h]]...)) }
  # flat map for the volume resource: "<backend key>/<volume>" (the backend key is the SVM's)
  lab_volumes = merge([for k, vols in local.fs_volumes : { for v, mb in vols : "${k}/${v}" => { svm = k, name = v, mb = mb } }]...)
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
    Name                  = "${var.name_prefix}-${lower(each.key)}-source"
    "drs-fsxn:host"       = each.key
    "drs-fsxn:source"     = "true"
    "drs-fsxn:deployment" = var.name_prefix # #317: the DiskReport association targets this deployment's hosts
  }

  lifecycle {
    ignore_changes = [ami]
  }
}

# Optional DRS replication template. Staging area in the DR AZ.
resource "aws_drs_replication_configuration_template" "lab" {
  count = var.manage_drs_replication_template ? 1 : 0

  associate_default_security_group = true
  # Off: "boot disk only" is a one-time choice at agent install. With the default (on) the agent adopts disks attached later, and a LUN
  # added to a protected host was replicated like a boot disk (issue 131). onboard.sh also sets this per source server.
  auto_replicate_new_disks                = false
  bandwidth_throttling                    = 0
  create_public_ip                        = false
  data_plane_routing                      = "PRIVATE_IP"
  default_large_staging_disk_type         = "GP3"
  ebs_encryption                          = "DEFAULT"
  replication_server_instance_type        = "t3.medium" # t3.small baseline (~16 MB/s) limited initial sync
  replication_servers_security_groups_ids = []
  staging_area_subnet_id                  = aws_subnet.private[1].id
  use_dedicated_replication_server        = false
  staging_area_tags                       = { project = "drs-fsxn-iscsi-dr", "drs-fsxn:deployment" = var.name_prefix }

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
