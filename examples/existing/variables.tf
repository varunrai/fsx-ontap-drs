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
  }))
  default = {}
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
