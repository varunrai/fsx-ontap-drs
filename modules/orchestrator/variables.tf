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
  description = "Subnet in the DR AZ for the DRS launch template and staging area. Not used by any resource here; passed through as an output for the DRS configuration scripts."
  type        = string
}

variable "recovery_security_group_ids" {
  description = "Existing production security group(s) applied by the orchestrator to an instance on a confirmed recovery. When create_recovery_iscsi_rules is true (default) the module creates TCP 3260 ingress from each of these groups to the FSxN security group. A deployment that already has such a rule must set create_recovery_iscsi_rules = false (or remove/import the existing rule) to avoid a duplicate-permission error."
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
  description = "Existing security group of the FSxN file system. The module adds ingress rules to it: TCP 3260 (iSCSI) from the drill-iSCSI SG, TCP 3260 from each recovery SG (only when create_recovery_iscsi_rules is true), and TCP 443 (ONTAP REST) from the Lambda SG."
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
  description = "ARN of the existing Secrets Manager secret ({\"username\", \"password\"}) the Lambda uses for ONTAP. The module never creates a secret."
  type        = string
}

variable "ontap_verify_tls" {
  description = "Verify the ONTAP REST TLS certificate. Set false only for a lab with the default self-signed certificate."
  type        = bool
  default     = true
}

variable "enable_lab_actions" {
  description = "Enable the mutating lab-only Lambda actions lab_setup and lab_cleanup (they map LUNs to arbitrary initiators and delete consistency groups). Must stay false outside the lab; only examples/lab sets it true."
  type        = bool
  default     = false
}

# ------------------------------------------------------------ drills and alerts
variable "drill_ttl_hours" {
  description = "Drill clones older than this raise an alert in the daily sweep."
  type        = number
  default     = 72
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
  description = "Optional e-mail subscribed to the SNS alert topic (empty = no subscription)."
  type        = string
  default     = ""
}
