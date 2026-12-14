output "vault_name" {
  description = "The standard vault the plan writes to (scripts/backup-restore-test.sh reads it)."
  value       = aws_backup_vault.this.name
}

output "vault_arn" {
  description = "ARN of the standard vault."
  value       = aws_backup_vault.this.arn
}

output "air_gapped_vault_arn" {
  description = "ARN of the air-gapped vault, or null when air_gapped is false."
  value       = var.air_gapped ? aws_backup_logically_air_gapped_vault.this[0].arn : null
}

output "plan_id" {
  description = "The AWS Backup plan id."
  value       = aws_backup_plan.this.id
}

output "restore_role_arn" {
  description = "IAM role AWS Backup uses for backups and restores (pass it to start-restore-job)."
  value       = aws_iam_role.backup.arn
}

output "failed_jobs_rule_name" {
  description = "EventBridge rule that publishes failed backup and copy jobs to alert_topic_arn (null without alert_failed_jobs)."
  value       = var.alert_failed_jobs ? aws_cloudwatch_event_rule.failed_jobs[0].name : null
}
