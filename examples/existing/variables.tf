variable "region" {
  description = "AWS Region of the FSxN file system and the DRS target."
  type        = string
}

variable "name_prefix" {
  description = "Prefix for resource names (also the SSM Parameter Store prefix /<name_prefix>)."
  type        = string
  default     = "drs-fsxn"
}

variable "environment" {
  description = "Environment tag value."
  type        = string
}

variable "tags" {
  description = "Additional tags applied to all resources (provider default_tags and module tags)."
  type        = map(string)
  default     = {}
}

# ------------------------------------------------------------ existing infrastructure
variable "vpc_id" {
  description = "Existing VPC for the orchestrator Lambda and its security groups."
  type        = string
}

variable "lambda_subnet_ids" {
  description = "Private subnets for the orchestrator Lambda (both AZs recommended)."
  type        = list(string)
}

variable "dr_subnet_id" {
  description = "Subnet in the DR AZ for the DRS launch template and staging area."
  type        = string
}

variable "recovery_security_group_ids" {
  description = "Existing production security group(s) applied to an instance on a confirmed recovery."
  type        = list(string)
}

variable "create_recovery_iscsi_rules" {
  description = "Create TCP 3260 ingress from recovery_security_group_ids to the FSxN SG. Set false if those rules already exist."
  type        = bool
  default     = true
}

variable "fsxn_security_group_id" {
  description = "Existing security group of the FSxN file system (one file system; leave empty with file_systems)."
  type        = string
  default     = ""
}

variable "fsxn_management_ip" {
  description = "FSxN file system management endpoint IP (ONTAP REST) (one file system; leave empty with file_systems)."
  type        = string
  default     = ""
}

variable "svm_name" {
  description = "Name of the SVM that serves the iSCSI LUNs (one file system; leave empty with file_systems)."
  type        = string
  default     = ""
}

variable "ontap_secret_arn" {
  description = "ARN of the existing Secrets Manager secret with the JSON keys username and password (one file system; leave empty with file_systems)."
  type        = string
  default     = ""
}

variable "file_systems" {
  description = "Several FSx for ONTAP file systems served by one orchestrator (#125), instead of the single-file-system variables. See the orchestrator module's file_systems and docs/architecture.md."
  type = map(object({
    management_ip           = string
    svm_name                = string
    ontap_secret_arn        = string
    security_group_id       = string
    file_system_id          = optional(string, "")
    param_prefix            = optional(string)
    status_ontap_secret_arn = optional(string, "")
    status_ontap_host       = optional(string, "")
    # #312: false on every entry but one that shares a security group (two SVMs of one file system); see the module
    manage_security_group_rules = optional(bool, true)
  }))
  default = {}
}

variable "secret_kms_key_arns" {
  description = "Customer managed KMS keys that encrypt the ONTAP secrets, if any (#315). Empty for the AWS managed key."
  type        = list(string)
  default     = []
}

variable "primary_file_system" {
  description = "With file_systems and no \"default\" entry: the key whose security group rules keep their addresses (#314)."
  type        = string
  default     = ""
}

variable "ontap_verify_tls" {
  description = "Verify the ONTAP REST TLS certificate. Set false only for the default self-signed certificate."
  type        = bool
  default     = true
}

variable "fsx_file_system_id" {
  description = "FSxN file system ID. Re-exported for the status page metrics and passed to the hosted status page; required when enable_status_page is true."
  type        = string
  default     = ""
}

# ------------------------------------------------------------ drills and alerts
variable "drill_ttl_hours" {
  description = "Drill clones older than this raise an alert in the daily sweep."
  type        = number
  default     = 72
}

variable "drill_qos_max_iops" {
  description = "QoS IOPS ceiling applied to drill FlexClones."
  type        = number
  default     = 5000
}

variable "drill_qos_max_mbps" {
  description = "QoS throughput ceiling (MBps) applied to drill FlexClones."
  type        = number
  default     = 50
}

variable "alert_email" {
  description = "Optional e-mail subscribed to the SNS alert topic (empty = no subscription)."
  type        = string
  default     = ""
}

# ------------------------------------------------------------ hosted status page (optional)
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
  description = "ARN of a Secrets Manager secret (JSON keys username and password) for a READ-ONLY ONTAP user. Required when enable_status_page is true; do not reuse the orchestrator's admin secret."
  type        = string
  default     = ""
}

# ---------------------------------------------------------------- #312: tuning inputs passed to the module.
# The defaults are the module's; its variables.tf describes and validates each one.

variable "lock_max_hours" {
  description = "Longest lock, in hours, the orchestrator may set or extend on a snapshot (#180). Keep it small in dev and test accounts: a locked snapshot blocks deleting its volume and file system until it expires."
  type        = number
  default     = 840
}

variable "verified_lock_hours" {
  description = "A passed drill extends the lock on the restore point it tested to this many hours (clipped to lock_max_hours)."
  type        = number
  default     = 840
}

variable "verified_warn_hours" {
  description = "The drill sweep alerts when a host's verified restore point stays locked for less than this many hours."
  type        = number
  default     = 48
}

variable "anomaly_growth_pct" {
  description = "The hourly ladder check flags a host when a protected volume's snapshot space grows by at least this percent of the volume per hour. Raise it for hosts with a high normal change rate."
  type        = number
  default     = 20
}

variable "enable_early_trigger" {
  description = "Start the attach as soon as a DRS launch is running, instead of waiting for DRS's post-launch action (#150)."
  type        = bool
  default     = true
}

variable "status_discovery_name_prefix" {
  description = "The status page shows other orchestrator deployments whose Lambda function name starts with this prefix."
  type        = string
  default     = "drs-fsxn"
}

variable "status_discovery_secret_arns" {
  description = "Read-only ONTAP secrets of the other file systems the status page may read."
  type        = list(string)
  default     = []
}

variable "status_cache_seconds" {
  description = "How long the status page Lambda caches a collected status (seconds)."
  type        = number
  default     = 30
}

variable "status_page_concurrency" {
  description = "Reserved concurrent executions for the status page Lambda."
  type        = number
  default     = 5
}

variable "status_drill_max_age_days" {
  description = "Readiness: a host whose last successful drill is older than this many days is flagged."
  type        = number
  default     = 30
}

variable "status_progress_stale_hours" {
  description = "Readiness: an onboard.sh progress record with no update for this many hours is stale."
  type        = number
  default     = 2
}

variable "status_ladder_stale_hours" {
  description = "Readiness: a protected volume whose newest locked snapshot is older than this many hours is flagged."
  type        = number
  default     = 2
}

variable "status_backup_test_max_age_days" {
  description = "Readiness: an AWS Backup restore test older than this many days is flagged."
  type        = number
  default     = 30
}

variable "status_readiness_ttl_seconds" {
  description = "How long the status page caches the per-host DRS launch settings (seconds)."
  type        = number
  default     = 300
}

# #328: the AWS Backup copy (modules/backup), off by default
variable "enable_backup" {
  description = "Deploy modules/backup: an AWS Backup plan for every FSx volume onboard.sh tags drs-fsxn:protect=true. Failed backup and copy jobs alert through the orchestrator's SNS topic."
  type        = bool
  default     = false
}

variable "backup_schedule" {
  description = "When AWS Backup copies the protected volumes (AWS Backup cron, UTC)."
  type        = string
  default     = "cron(0 */6 * * ? *)"
}

variable "backup_retention_days" {
  description = "How long recovery points stay in the standard vault."
  type        = number
  default     = 7
}

variable "backup_air_gapped" {
  description = "Also copy every recovery point into a logically air-gapped vault (it cannot be deleted, and bills, until its minimum retention has passed)."
  type        = bool
  default     = false
}

variable "backup_air_gapped_retention_days" {
  description = "Minimum retention of the air-gapped vault, in days (at least 7)."
  type        = number
  default     = 7
}

variable "backup_copy_to_vault_arn" {
  description = "Optional vault ARN in another account or Region that every recovery point is also copied to."
  type        = string
  default     = ""
}

variable "backup_copy_retention_days" {
  description = "How long copies in backup_copy_to_vault_arn are kept."
  type        = number
  default     = 35
}
