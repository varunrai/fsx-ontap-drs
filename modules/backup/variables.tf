variable "name_prefix" {
  description = "Prefix for the vault, plan, selection and role names."
  type        = string
}

variable "schedule" {
  description = "When AWS Backup copies the protected FSx volumes (AWS Backup cron, UTC)."
  type        = string
  default     = "cron(0 */6 * * ? *)"
}

variable "retention_days" {
  description = "How long recovery points stay in the module's standard vault."
  type        = number
  default     = 7
  validation {
    condition     = var.retention_days >= 1 && floor(var.retention_days) == var.retention_days
    error_message = "retention_days must be a whole number of days, at least 1."
  }
}

variable "force_destroy" {
  description = "Delete the standard vault's recovery points when the vault is destroyed. Lab and dev only: in production a destroy must not take the backups with it."
  type        = bool
  default     = false
}

variable "air_gapped" {
  description = "Also create a logically air-gapped vault and copy every recovery point into it. Its recovery points cannot be deleted before air_gapped_retention_days, so the vault cannot be destroyed (and keeps billing) until then. AWS Backup copies only resources it does not fully manage, such as FSx for ONTAP, when they are encrypted with a customer managed KMS key: a file system on the AWS managed key may fail every copy (to be confirmed in the lab, #188). The same may apply to copy_to_vault_arn in another account."
  type        = bool
  default     = false
}

variable "air_gapped_retention_days" {
  description = "Minimum (and copy) retention of the air-gapped vault, in days. AWS requires at least 7."
  type        = number
  default     = 7
  validation {
    condition     = var.air_gapped_retention_days >= 7 && floor(var.air_gapped_retention_days) == var.air_gapped_retention_days
    error_message = "air_gapped_retention_days must be a whole number of days, at least 7."
  }
}

variable "copy_to_vault_arn" {
  description = "Optional vault ARN (any account or Region, created by you) that every recovery point is also copied to. Empty: no such copy."
  type        = string
  default     = ""
  validation {
    condition     = var.copy_to_vault_arn == "" || can(regex("^arn:aws[a-z-]*:backup:[a-z0-9-]+:[0-9]{12}:backup-vault:.+$", var.copy_to_vault_arn))
    error_message = "copy_to_vault_arn must be an AWS Backup vault ARN or empty."
  }
}

variable "copy_retention_days" {
  description = "How long copies in copy_to_vault_arn are kept."
  type        = number
  default     = 35
  validation {
    condition     = var.copy_retention_days >= 1 && floor(var.copy_retention_days) == var.copy_retention_days
    error_message = "copy_retention_days must be a whole number of days, at least 1."
  }
}

variable "tags" {
  description = "Tags for every resource the module creates."
  type        = map(string)
  default     = {}
}

variable "alert_failed_jobs" {
  description = "Publish failed jobs to alert_topic_arn: a backup job of the module's vault that ends FAILED, ABORTED or EXPIRED, and a copy job out of it that ends FAILED (an EventBridge rule). A separate switch because the topic ARN is often not known until apply (the orchestrator's topic in the same root module)."
  type        = bool
  default     = false
}

variable "alert_topic_arn" {
  description = "SNS topic for alert_failed_jobs. It must let events.amazonaws.com publish, as the orchestrator's alert topic does."
  type        = string
  default     = ""
  validation {
    condition     = var.alert_topic_arn == "" || can(regex("^arn:aws[a-z-]*:sns:[a-z0-9-]+:[0-9]{12}:.+$", var.alert_topic_arn))
    error_message = "alert_topic_arn must be an SNS topic ARN or empty."
  }
}
