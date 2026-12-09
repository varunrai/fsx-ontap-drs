# FSxN iSCSI orchestrator for AWS DRS: Lambda, SSM documents, EventBridge, SNS, IAM and the isolated,
# drill-iSCSI and Lambda security groups. The caller owns the provider (region, default_tags), the VPC,
# the FSxN file system, SVM and its security group, the ONTAP secret and the production security group.

locals {
  param_prefix = "/${var.name_prefix}"
  tags         = merge(var.tags, { environment = var.environment })

  # #125: the file systems (backends) this orchestrator serves. The single form is the one backend "default" built
  # from the single-file-system variables, so it renders exactly what it did before the registry existed.
  registry_mode = length(var.file_systems) > 0
  backends = local.registry_mode ? tomap({
    for k, fs in var.file_systems : k => {
      management_ip     = fs.management_ip
      svm_name          = fs.svm_name
      ontap_secret_arn  = fs.ontap_secret_arn
      security_group_id = fs.security_group_id
      file_system_id    = fs.file_system_id
      # one prefix per file system: "default" (or the only one) keeps the deployment prefix
      param_prefix = (fs.param_prefix != null ? trimsuffix(fs.param_prefix, "/")
      : (k == "default" || length(var.file_systems) == 1 ? local.param_prefix : "${local.param_prefix}-${k}"))
      status_ontap_secret_arn = fs.status_ontap_secret_arn
      status_ontap_host       = fs.status_ontap_host != "" ? fs.status_ontap_host : fs.management_ip
    }
    }) : tomap({
    default = {
      management_ip           = var.fsxn_management_ip
      svm_name                = var.svm_name
      ontap_secret_arn        = var.ontap_secret_arn
      security_group_id       = var.fsxn_security_group_id
      file_system_id          = var.fsxn_file_system_id
      param_prefix            = local.param_prefix
      status_ontap_secret_arn = var.status_ontap_secret_arn
      status_ontap_host       = var.status_ontap_host != "" ? var.status_ontap_host : var.fsxn_management_ip
    }
  })
  # "default" first, then by name: the first backend keeps the single form's resource addresses and indexes
  backend_keys  = concat([for k in keys(local.backends) : k if k == "default"], [for k in keys(local.backends) : k if k != "default"])
  first_backend = local.backends[local.backend_keys[0]]
  other_backends = {
    for k in slice(local.backend_keys, 1, length(local.backend_keys)) : k => local.backends[k]
  }
  backends_param = "${local.param_prefix}/backends"

  single_form_values = [var.fsxn_management_ip, var.svm_name, var.ontap_secret_arn, var.fsxn_security_group_id]
  # problems with the inputs, checked by a precondition on the Lambda (they span several variables)
  input_errors = compact([
    local.registry_mode && anytrue([for v in concat(local.single_form_values, [var.fsxn_file_system_id, var.status_ontap_secret_arn, var.status_ontap_host]) : v != ""]) ?
    "file_systems is set: leave fsxn_management_ip, svm_name, ontap_secret_arn, fsxn_security_group_id, fsxn_file_system_id and status_ontap_* empty (each file system carries its own)" : "",
    !local.registry_mode && anytrue([for v in local.single_form_values : v == ""]) ?
    "set either file_systems or all of fsxn_management_ip, svm_name, ontap_secret_arn and fsxn_security_group_id" : "",
    length(distinct([for b in values(local.backends) : b.param_prefix])) != length(local.backends) ?
    "file_systems: two file systems share an SSM prefix (param_prefix); each needs its own" : "",
    length(distinct([for b in values(local.backends) : "${b.management_ip}|${b.svm_name}"])) != length(local.backends) ?
    "file_systems: two entries name the same management_ip and svm_name" : "",
  ])
}
