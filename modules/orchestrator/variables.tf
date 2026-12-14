variable "name_prefix" {
  description = "Prefix for resource names (also the SSM Parameter Store prefix /<name_prefix>)."
  type        = string
  default     = "drs-fsxn"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name_prefix))
    error_message = "name_prefix must be 3-21 lowercase alphanumerics/hyphens, starting with a letter."
  }
}

variable "environment" {
  description = "Environment tag value applied to the module's resources."
  type        = string
}

variable "tags" {
  description = "Additional tags on the module's resources (the caller's provider default_tags still apply)."
  type        = map(string)
  default     = {}
}

# ------------------------------------------------------------ network
variable "vpc_id" {
  description = "Existing VPC for the orchestrator Lambda and the isolated / drill-iSCSI security groups."
  type        = string
}

variable "lambda_subnet_ids" {
  description = "Private subnets for the orchestrator Lambda. They need a route to the FSxN management endpoint and to the AWS APIs (NAT or VPC endpoints). Use subnets in both AZs so the Lambda survives the loss of the production AZ."
  type        = list(string)

  validation {
    condition     = length(var.lambda_subnet_ids) > 0
    error_message = "lambda_subnet_ids must contain at least one subnet."
  }
}

variable "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area. The module creates nothing in it: it tags the Lambda with it, passes it to the status page's readiness checks (the expected launch subnet), and outputs it for the DRS configuration scripts."
  type        = string
}

variable "recovery_security_group_ids" {
  description = "Existing production security group(s) applied by the orchestrator to an instance on a confirmed recovery. When create_recovery_iscsi_rules is true (default) the module creates TCP 3260 ingress from each of these groups to the FSxN security group. A deployment that already has such a rule must set create_recovery_iscsi_rules = false (or remove/import the existing rule) to avoid a duplicate-permission error. The rules are keyed by position (the IDs may be unknown at plan time): only append to this list. Removing or reordering an entry rewrites the rules after it, and can fail on a duplicate rule (#314)."
  type        = list(string)

  validation {
    condition     = length(var.recovery_security_group_ids) > 0
    error_message = "recovery_security_group_ids must contain at least one security group."
  }
}

# ------------------------------------------------------------ FSxN / ONTAP
variable "create_recovery_iscsi_rules" {
  description = "Create the TCP 3260 ingress rules from recovery_security_group_ids to the FSxN security group. Set false when those rules already exist."
  type        = bool
  default     = true
}

variable "fsxn_security_group_id" {
  description = "Single form (one file system; leave empty with file_systems). Existing security group of the FSxN file system. The module adds ingress rules to it: TCP 3260 (iSCSI) from the drill-iSCSI SG, TCP 3260 from each recovery SG (only when create_recovery_iscsi_rules is true), and TCP 443 (ONTAP REST) from the Lambda SG."
  type        = string
  default     = ""
}

variable "fsxn_management_ip" {
  description = "Single form (leave empty with file_systems). FSxN file system management endpoint IP (ONTAP REST)."
  type        = string
  default     = ""
}

variable "svm_name" {
  description = "Single form (leave empty with file_systems). Name of the SVM that serves the iSCSI LUNs."
  type        = string
  default     = ""
}

variable "secret_kms_key_arns" {
  description = "ARNs of the customer managed KMS keys that encrypt the ONTAP secrets (admin and read-only), if any (#315). The orchestrator role, and the status page role when it is on, get kms:Decrypt on them, only through Secrets Manager (kms:ViaService). Empty for secrets on the AWS managed key."
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for a in var.secret_kms_key_arns : can(regex("^arn:aws[a-z-]*:kms:[a-z0-9-]+:[0-9]{12}:key/", a))])
    error_message = "secret_kms_key_arns must be KMS key ARNs (arn:<partition>:kms:<region>:<account>:key/<id>), not aliases."
  }
}

variable "ontap_secret_arn" {
  description = "Single form (leave empty with file_systems). ARN of the existing Secrets Manager secret ({\"username\", \"password\"}) the Lambda uses for ONTAP. The module never creates a secret."
  type        = string
  default     = ""
}

variable "primary_file_system" {
  description = "Registry form (#314): the file_systems key whose security group rules keep the single form's resource addresses (the others are keyed by name). Default: \"default\" when there is such an entry, else the only entry. Required with several entries and no \"default\": set it to the file system that is first by name today, and keep it, so adding a file system never moves its rules."
  type        = string
  default     = ""
}

variable "file_systems" {
  description = <<-EOT
    Registry form (#125): the FSx for ONTAP file systems (one SVM each) this one orchestrator serves, by name. Use it
    instead of fsxn_management_ip / svm_name / ontap_secret_arn / fsxn_security_group_id / fsxn_file_system_id /
    status_ontap_*, which must then stay empty. Names match ^[a-z0-9][a-z0-9_-]{0,31}$. Host records live under
    param_prefix: by default /<name_prefix> for the file system named "default" and /<name_prefix>-<name> for
    every other one (also when it is the only one); prefixes must differ. Entries sharing a security group: set
    manage_security_group_rules = false on all but one. To move a single-form deployment here without moving
    its records or rules, name its file system "default".
  EOT
  type = map(object({
    management_ip           = string
    svm_name                = string
    ontap_secret_arn        = string
    security_group_id       = string
    file_system_id          = optional(string, "")
    param_prefix            = optional(string)
    status_ontap_secret_arn = optional(string, "") # read-only ONTAP user for the status page
    status_ontap_host       = optional(string, "") # default: management_ip
    # false: this entry's security group already gets the rules from another entry (two SVMs of one file system,
    # or file systems sharing a security group); AWS refuses a duplicate rule. The first file system must keep true.
    manage_security_group_rules = optional(bool, true)
  }))
  default = {}

  validation {
    condition     = alltrue([for k in keys(var.file_systems) : can(regex("^[a-z0-9][a-z0-9_-]{0,31}$", k))])
    error_message = "file_systems names must match ^[a-z0-9][a-z0-9_-]{0,31}$."
  }
  validation {
    condition = alltrue([for fs in values(var.file_systems) :
    fs.param_prefix == null || can(regex("^/[A-Za-z0-9_./-]+$", fs.param_prefix))])
    error_message = "file_systems param_prefix must be an SSM path matching ^/[A-Za-z0-9_./-]+$."
  }
}

variable "ontap_verify_tls" {
  description = "Verify the ONTAP REST TLS certificate. Set false only for a lab with the default self-signed certificate."
  type        = bool
  default     = true
}

variable "enable_lab_actions" {
  description = "Enable the mutating lab-only Lambda actions lab_setup, lab_cleanup and lab_release_ladder (they map LUNs to arbitrary initiators, delete consistency groups and take the locked snapshot ladder off the lab volumes). Must stay false outside the lab; only examples/lab sets it true."
  type        = bool
  default     = false
}

# ------------------------------------------------------------ drills and alerts
variable "drill_ttl_hours" {
  description = "Drill clones older than this raise an alert in the daily sweep."
  type        = number
  default     = 72
}

variable "lock_max_hours" {
  description = "Longest lock, in hours, the orchestrator may set or extend on a snapshot (#180). Every lock is clipped to it. Keep it small (a few hours) in lab and dev environments: a locked snapshot blocks deleting its volume and file system until it expires."
  type        = number
  default     = 840
  validation {
    condition     = var.lock_max_hours >= 1 && var.lock_max_hours <= 8760 && floor(var.lock_max_hours) == var.lock_max_hours
    error_message = "lock_max_hours must be a whole number of hours between 1 and 8760."
  }
}

variable "verified_lock_hours" {
  description = "A drill that passed extends the lock on the restore point it tested to this many hours (#180). Clipped to lock_max_hours; a lock is never shortened. Keep it longer than the drill cadence (status_drill_max_age_days), or the verified point loses its lock between drills and the sweep and the status page report it as critical."
  type        = number
  default     = 840
  validation {
    condition     = var.verified_lock_hours >= 1 && var.verified_lock_hours <= 8760 && floor(var.verified_lock_hours) == var.verified_lock_hours
    error_message = "verified_lock_hours must be a whole number of hours between 1 and 8760."
  }
}

variable "verified_warn_hours" {
  description = "The drill sweep alerts when a host's verified-good restore point stays locked for less than this many hours (#180). Never wider than half the verified lock (min(verified_lock_hours, lock_max_hours) / 2)."
  type        = number
  default     = 48
  validation {
    condition     = var.verified_warn_hours >= 1 && var.verified_warn_hours <= 8760 && floor(var.verified_warn_hours) == var.verified_warn_hours
    error_message = "verified_warn_hours must be a whole number of hours between 1 and 8760."
  }
}

variable "anomaly_growth_pct" {
  description = "The hourly ladder check (#180) flags a host when a protected volume's snapshot space grows by at least this percent of the volume size per hour (a ransomware rewrite shows here). It then freezes the verified-good restore point and alerts. Tune it from your normal change rate."
  type        = number
  default     = 20
  validation {
    condition     = var.anomaly_growth_pct >= 1 && var.anomaly_growth_pct <= 1000 && floor(var.anomaly_growth_pct) == var.anomaly_growth_pct
    error_message = "anomaly_growth_pct must be a whole number between 1 and 1000."
  }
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

variable "enable_early_trigger" {
  description = "Start the attach as soon as a DRS launch is running and its SSM agent is online, instead of waiting for DRS's post-launch action (about 6 minutes later), which stays as the fallback (#150). An EventBridge rule sends every EC2 `running` event in the Region to the orchestrator Lambda, which ignores instances that are not isolated DRS launches."
  type        = bool
  default     = true
}

variable "alert_email" {
  description = "Optional e-mail subscribed to the SNS alert topic (empty = no subscription)."
  type        = string
  default     = ""
}

# ------------------------------------------------------------ hosted status page (optional)
variable "enable_status_page" {
  description = "Deploy the optional hosted status page: a read-only Lambda behind a Function URL that serves the status UI and its redacted JSON. Phase 1 is unauthenticated (authorization_type NONE); every value it returns is redacted."
  type        = bool
  default     = false
}

variable "status_ontap_secret_arn" {
  description = "ARN of a Secrets Manager secret ({\"username\", \"password\"}) for a READ-ONLY ONTAP user, used only by the status page Lambda. Do not reuse the orchestrator's admin secret. Required when enable_status_page is true."
  type        = string
  default     = ""
}

variable "status_ontap_host" {
  description = "Management endpoint the status Lambda connects to with its read-only ONTAP user; leave empty for a cluster-level fsxadmin-readonly user (uses fsxn_management_ip); for an SVM-scoped user set the SVM management IP."
  type        = string
  default     = ""
}

variable "status_discovery_name_prefix" {
  description = "Other orchestrator deployments (other FSx for ONTAP file systems) whose Lambda function name starts with this prefix and that carry the drs-fsxn:backend tag are shown on the status page. The status role may read SSM parameters under /<prefix>*. Deployments whose name_prefix does not start with it are not discovered."
  type        = string
  default     = "drs-fsxn"

  validation {
    # #317: "" would grant the unauthenticated page's role GetParametersByPath on parameter/* and match every function
    condition     = can(regex("^[A-Za-z0-9][A-Za-z0-9_.-]{2,}$", var.status_discovery_name_prefix))
    error_message = "status_discovery_name_prefix must be at least 3 characters of letters, digits, '_', '.' or '-', starting with a letter or digit."
  }
}

variable "status_discovery_secret_arns" {
  description = "ARNs (or ARN patterns) of the read-only ONTAP secrets of the other file systems the status page may read, in addition to status_ontap_secret_arn. Each other deployment publishes its secret in its drs-fsxn:status-secret-arn tag; the page can only use the ones listed here."
  type        = list(string)
  default     = []
}

variable "fsxn_file_system_id" {
  description = "FSxN file system ID (fs-...), read by the status page for metrics and describe calls. Required when enable_status_page is true."
  type        = string
  default     = ""
}

variable "status_cache_seconds" {
  description = "How long the status page Lambda caches a collected status (seconds). Bounds the load the public page can put on ONTAP and the AWS APIs."
  type        = number
  default     = 30

  validation {
    condition     = var.status_cache_seconds >= 1
    error_message = "status_cache_seconds must be at least 1."
  }
}

variable "status_page_concurrency" {
  description = "Reserved concurrent executions for the status page Lambda. Caps the load the unauthenticated page can generate."
  type        = number
  default     = 5

  validation {
    condition     = var.status_page_concurrency >= 1
    error_message = "status_page_concurrency must be at least 1."
  }
}

variable "status_drill_max_age_days" {
  description = "Readiness check: a host whose last successful drill is older than this many days is flagged (warn)."
  type        = number
  default     = 30

  validation {
    condition     = var.status_drill_max_age_days > 0
    error_message = "status_drill_max_age_days must be greater than 0."
  }
}

variable "status_progress_stale_hours" {
  description = "Readiness check: an onboard.sh progress record still 'running' with no update for this many hours is flagged as stale (warn)."
  type        = number
  default     = 2

  validation {
    condition     = var.status_progress_stale_hours > 0
    error_message = "status_progress_stale_hours must be greater than 0."
  }
}

variable "status_ladder_stale_hours" {
  description = "Readiness check (#180): a protected volume whose newest locked snapshot is older than this many hours is flagged (warn); none at all is crit."
  type        = number
  default     = 2

  validation {
    condition     = var.status_ladder_stale_hours > 0
    error_message = "status_ladder_stale_hours must be greater than 0."
  }
}

variable "status_backup_test_max_age_days" {
  description = "Readiness check (#180): an AWS Backup restore test (scripts/backup-restore-test.sh) older than this many days is flagged (warn)."
  type        = number
  default     = 30

  validation {
    condition     = var.status_backup_test_max_age_days > 0
    error_message = "status_backup_test_max_age_days must be greater than 0."
  }
}

variable "status_readiness_ttl_seconds" {
  description = "How long the status page caches the per-host DRS launch settings read for the readiness checks (seconds)."
  type        = number
  default     = 300

  validation {
    condition     = var.status_readiness_ttl_seconds > 0
    error_message = "status_readiness_ttl_seconds must be greater than 0."
  }
}
