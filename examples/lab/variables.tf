variable "region" {
  description = "AWS Region for the lab. Required: there is no default, so the lab never lands in a Region you did not choose."
  type        = string
}

variable "creator_tag" {
  description = "Value for the mandatory creator tag."
  type        = string
}

variable "extra_tags" {
  description = "Additional tags on all resources, e.g. account governance tags required to keep instances running."
  type        = map(string)
  default     = {}
}

variable "environment" {
  description = "Environment tag value."
  type        = string
  default     = "lab"
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "drs-fsxn"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name_prefix))
    error_message = "name_prefix must be 3-21 lowercase alphanumerics/hyphens, starting with a letter."
  }
}

variable "vpc_cidr" {
  description = "CIDR for the lab VPC."
  type        = string
  default     = "10.50.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a valid CIDR."
  }
}

variable "admin_cidr" {
  description = "Optional CIDR allowed to RDP to lab instances (empty disables RDP; use SSM Fleet Manager instead)."
  type        = string
  default     = ""

  validation {
    condition     = var.admin_cidr == "" || can(cidrhost(var.admin_cidr, 0))
    error_message = "admin_cidr must be empty or a valid CIDR."
  }
}

variable "fsxn_throughput_mbps" {
  description = "FSxN throughput capacity (MBps)."
  type        = number
  default     = 128
}

variable "fsxn_storage_gb" {
  description = "FSxN SSD storage capacity (GiB)."
  type        = number
  default     = 1024
}

variable "lab_volumes" {
  description = "FSxN volumes (name -> MB) for the source servers' LUNs. null (default): one volume <host>_data (150 GiB) per lab source holding both LUNs, so the locked snapshot ladder applies (#196: ONTAP cannot lock snapshots on consistency-group members)."
  type        = map(number)
  default     = null
}

variable "source_hostname" {
  description = "Windows computer name of the lab source server (also defines its initial IQN)."
  type        = string
  default     = "APP01"

  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9-]{1,14}$", var.source_hostname))
    error_message = "source_hostname must be a valid NetBIOS name (max 15 chars)."
  }
}

variable "additional_source_hostnames" {
  description = "More lab source servers next to source_hostname, e.g. [\"APP02\"]. Each gets its own Windows instance, volumes, LUNs, igroup and consistency group. lab-up.sh prepares them all and onboards only source_hostname unless --onboard-all."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for h in var.additional_source_hostnames : can(regex("^[A-Za-z][A-Za-z0-9-]{1,14}$", h))]) && length(distinct([for h in concat([var.source_hostname], var.additional_source_hostnames) : upper(h)])) == length(var.additional_source_hostnames) + 1
    error_message = "additional_source_hostnames must be distinct valid NetBIOS names (max 15 chars), different from source_hostname."
  }
}

variable "additional_file_systems" {
  description = "More FSx for ONTAP file systems, each with its own lab sources: { <name> = [hostnames] }, e.g. { secondary = [\"APP03\"], third = [\"APP04\", \"APP05\"] }. Every hostname becomes a lab source on that file system (do not repeat it in additional_source_hostnames, which stay on the primary file system). Each file system gets its own SVM, ONTAP secret and security group; the one orchestrator serves them all (#125): the primary file system is registered as \"default\" (host records under /<name_prefix>), each name here under its own name (/<name_prefix>-<name>). Empty (default): one file system."
  type        = map(list(string))
  default     = {}

  validation {
    condition     = alltrue([for k, v in var.additional_file_systems : can(regex("^[a-z][a-z0-9]{0,9}$", k)) && !contains(["primary", "default"], k) && length(v) > 0])
    error_message = "additional_file_systems names must be 1-10 lowercase letters/digits starting with a letter, not \"primary\" or \"default\" (the primary file system's names), and each needs at least one hostname."
  }

  validation {
    condition     = alltrue([for h in flatten(values(var.additional_file_systems)) : can(regex("^[A-Za-z][A-Za-z0-9-]{1,14}$", h))]) && length(distinct([for h in concat([var.source_hostname], var.additional_source_hostnames, flatten(values(var.additional_file_systems))) : upper(h)])) == 1 + length(var.additional_source_hostnames) + length(flatten(values(var.additional_file_systems)))
    error_message = "additional_file_systems hostnames must be valid NetBIOS names (max 15 chars) and distinct from every other lab source."
  }
}

variable "additional_file_system_prefixes" {
  description = "Only for a lab deployed before #313, which named its additional file systems' resources by position (<name_prefix>2, <name_prefix>3, ... in the sorted names): { <name> = \"<old prefix>\" } keeps those names, so the upgrade replaces nothing. Without it each file system is named <name_prefix>-<name>. Leave empty for a new lab."
  type        = map(string)
  default     = {}

  validation {
    condition     = alltrue([for k, v in var.additional_file_system_prefixes : can(regex("^[a-z][a-z0-9-]{0,30}$", v))])
    error_message = "additional_file_system_prefixes values must be lowercase resource-name prefixes such as \"drs-fsxn2\"."
  }
}

variable "additional_svms" {
  description = "More SVMs on the primary file system, each with its own lab sources: { <name> = [hostnames] }, e.g. { test = [\"APP05\"] } (#238). Each SVM (ONTAP name svm_<name>) is its own entry in the orchestrator's backend registry under <name> (/<name_prefix>-<name>), on the same file system as \"default\": it shares the file system's admin secret and security group (the security group rules stay with \"default\"). Hostnames must not repeat any other lab source. Empty (default): one SVM per file system."
  type        = map(list(string))
  default     = {}

  validation {
    condition     = alltrue([for k, v in var.additional_svms : can(regex("^[a-z][a-z0-9]{0,9}$", k)) && !contains(["primary", "default"], k) && !contains(keys(var.additional_file_systems), k) && length(v) > 0])
    error_message = "additional_svms names must be 1-10 lowercase letters/digits starting with a letter, not \"primary\", \"default\" or an additional_file_systems name (every name is a registry entry), and each needs at least one hostname."
  }

  validation {
    condition     = alltrue([for h in flatten(values(var.additional_svms)) : can(regex("^[A-Za-z][A-Za-z0-9-]{1,14}$", h))]) && length(distinct([for h in concat([var.source_hostname], var.additional_source_hostnames, flatten(values(var.additional_file_systems)), flatten(values(var.additional_svms))) : upper(h)])) == 1 + length(var.additional_source_hostnames) + length(flatten(values(var.additional_file_systems))) + length(flatten(values(var.additional_svms)))
    error_message = "additional_svms hostnames must be valid NetBIOS names (max 15 chars) and distinct from every other lab source."
  }
}

variable "source_instance_type" {
  description = "Instance type for the lab source server (configure-drs.sh sets the same type in the DRS launch template)."
  type        = string
  default     = "t3.large"
}

variable "source_root_volume_gb" {
  description = "Source C: size (gp3). DRS replicates the whole disk, so smaller = faster initial sync. Windows 2022 image minimum is 30."
  type        = number
  default     = 35

  validation {
    condition     = var.source_root_volume_gb >= 30
    error_message = "source_root_volume_gb must be >= 30 (Windows Server 2022 AMI size)."
  }
}

variable "drill_ttl_hours" {
  description = "Drill clones older than this raise an alert in the daily sweep."
  type        = number
  default     = 72
}

variable "lock_max_hours" {
  description = "Longest snapshot lock in the lab (#180). A locked snapshot blocks deleting its volume and the file system; lab-down.sh waits for or reports any running lock."
  type        = number
  default     = 3
}

variable "drill_qos_max_iops" {
  description = "QoS IOPS ceiling applied to drill FlexClones (G-08)."
  type        = number
  default     = 5000
}

variable "drill_qos_max_mbps" {
  description = "QoS throughput ceiling (MBps) applied to drill FlexClones (G-08)."
  type        = number
  default     = 50
}

variable "alert_email" {
  description = "Optional e-mail subscribed to the SNS alert topic."
  type        = string
  default     = ""
}

variable "enable_status_page" {
  description = "Deploy the optional hosted status page (read-only Lambda behind a Function URL; phase 1 is unauthenticated, data always redacted)."
  type        = bool
  default     = false
}

variable "status_ontap_host" {
  description = "Management endpoint the status page connects to with its read-only ONTAP user; for an SVM-scoped user this is the SVM management IP. Empty means use the FSxN cluster management IP."
  type        = string
  default     = ""
}

variable "status_ontap_secret_arn" {
  description = "ARN of a Secrets Manager secret (JSON keys username and password) for a READ-ONLY ONTAP user. Required when enable_status_page is true; do not reuse the lab admin secret."
  type        = string
  default     = ""
}

variable "additional_status_ontap" {
  description = "Hosted status page only: the READ-ONLY ONTAP user of each additional file system or SVM, { <additional_file_systems or additional_svms name> = { secret_arn = \"arn:...\", host = \"\" } }. host is the management endpoint for that user (an SVM-scoped user needs the SVM management IP); empty means the file system's cluster management IP. With enable_status_page every file system needs one (status_ontap_secret_arn covers the primary)."
  type = map(object({
    secret_arn = string
    host       = optional(string, "")
  }))
  default = {}

  validation {
    condition     = alltrue([for k in keys(var.additional_status_ontap) : contains(concat(keys(var.additional_file_systems), keys(var.additional_svms)), k)])
    error_message = "additional_status_ontap keys must be names in additional_file_systems or additional_svms."
  }
  validation {
    condition = !var.enable_status_page || alltrue([
      for k in concat(keys(var.additional_file_systems), keys(var.additional_svms)) : try(var.additional_status_ontap[k].secret_arn, "") != ""
    ])
    error_message = "enable_status_page needs a read-only ONTAP user on every file system and SVM: set additional_status_ontap.<name>.secret_arn for each additional_file_systems and additional_svms name (status_ontap_secret_arn covers the primary)."
  }
}

variable "manage_drs_replication_template" {
  description = "Create the DRS replication configuration template (requires DRS to be initialized and no existing template)."
  type        = bool
  default     = false
}

variable "enable_backup" {
  description = "Deploy modules/backup (#180): an AWS Backup plan for the FSx volumes onboard.sh tags drs-fsxn:protect=true, into a standard vault that lab-down deletes with its recovery points."
  type        = bool
  default     = false
}

variable "backup_air_gapped" {
  description = "Also copy into a logically air-gapped vault. It cannot be deleted before its minimum retention (7 days) and bills until then; lab-down leaves it in place and names it."
  type        = bool
  default     = false
}
