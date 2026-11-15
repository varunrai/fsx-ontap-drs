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
  description = "Existing security group of the FSxN file system."
  type        = string
}

variable "fsxn_management_ip" {
  description = "FSxN file system management endpoint IP (ONTAP REST)."
  type        = string
}

variable "svm_name" {
  description = "Name of the SVM that serves the iSCSI LUNs."
  type        = string
}

variable "ontap_secret_arn" {
  description = "ARN of the existing Secrets Manager secret with the JSON keys username and password."
  type        = string
}

variable "ontap_verify_tls" {
  description = "Verify the ONTAP REST TLS certificate. Set false only for the default self-signed certificate."
  type        = bool
  default     = true
}

variable "fsx_file_system_id" {
  description = "Optional FSxN file system ID, re-exported for the status page metrics."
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
