locals {
  guest_lib = file("${path.module}/../guest/FsxnDr.ps1")

  # Every guest document installs the current library, so a replica never runs a stale copy from C:.
  guest_preamble = [
    "$ErrorActionPreference = 'Stop'",
    "$root = 'C:\\ProgramData\\FsxnDr'",
    "New-Item -ItemType Directory -Path $root -Force | Out-Null",
    "$lib = @'",
    local.guest_lib,
    "'@",
    "Set-Content -Path \"$root\\FsxnDr.ps1\" -Value $lib -Encoding UTF8",
    ". \"$root\\FsxnDr.ps1\"",
  ]
}

resource "aws_ssm_document" "guest_attach" {
  name            = "${var.name_prefix}-GuestAttach"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "DRS post-launch guest phases for FSxN iSCSI LUNs: identity (IQN), login, attach."
    parameters = {
      Phase = {
        type          = "String"
        allowedValues = ["identity", "login", "attach"]
      }
      PlanB64 = {
        type           = "String"
        description    = "Base64 JSON plan from the orchestrator Lambda."
        allowedPattern = "^[A-Za-z0-9+/=]+$"
      }
    }
    mainSteps = [{
      action = "aws:runPowerShellScript"
      name   = "phase"
      inputs = {
        timeoutSeconds = "1500"
        runCommand = concat(local.guest_preamble, [
          "switch ('{{ Phase }}') { 'identity' { Invoke-FsxnIdentity -PlanB64 '{{ PlanB64 }}' } 'login' { Invoke-FsxnLogin -PlanB64 '{{ PlanB64 }}' } 'attach' { Invoke-FsxnAttach -PlanB64 '{{ PlanB64 }}' } }",
        ])
      }
    }]
  })
}

# Status page: the guest publishes drive letter -> LUN serial + usage to <prefix>/disks/<instance-id>.
# Display only; runs every 30 min on source, drill and recovery instances (DRS copies the tag).
resource "aws_ssm_document" "disk_report" {
  name            = "${var.name_prefix}-DiskReport"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Publish the iSCSI data-disk report (letters, labels, sizes, free space) for the status page."
    parameters = {
      ParamPrefix = { type = "String", default = local.param_prefix, allowedPattern = "^/[A-Za-z0-9_./-]+$" }
    }
    mainSteps = [{
      action = "aws:runPowerShellScript"
      name   = "report"
      inputs = {
        timeoutSeconds = "300"
        runCommand = concat(local.guest_preamble, [
          "Publish-FsxnDiskReport -Name ('{{ ParamPrefix }}/disks/' + (Get-FsxnImdsInstanceId))",
        ])
      }
    }]
  })
}

resource "aws_ssm_association" "disk_report" {
  name                = aws_ssm_document.disk_report.name
  association_name    = "${var.name_prefix}-disk-report"
  schedule_expression = "rate(30 minutes)"

  targets {
    key    = "tag-key"
    values = ["drs-fsxn:host"]
  }
}

# Lab only: prepares the source server. Production sources need no changes for this solution.
resource "aws_ssm_document" "lab_setup" {
  name            = "${var.name_prefix}-LabSetup"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Lab: MPIO (two passes; caller reboots between them), iSCSI login, initialise RAW lab disks."
    parameters = {
      IscsiTargets = { type = "String", default = "", description = "Comma-separated FSxN iSCSI endpoint IPs", allowedPattern = "^[0-9.,]*$" }
      Step = {
        type          = "String"
        allowedValues = ["mpio", "connect", "labdisks"]
      }
    }
    mainSteps = [{
      action = "aws:runPowerShellScript"
      name   = "setup"
      inputs = {
        timeoutSeconds = "1800"
        runCommand = concat(local.guest_preamble, [
          "$targets = '{{ IscsiTargets }}'.Split(',') | Where-Object { $_ }",
          "switch ('{{ Step }}') {",
          "  'mpio'     { Initialize-FsxnMpio }",
          "  'connect'  { Assert-FsxnMpio; Connect-FsxnTarget -Targets $targets -SessionsPerTarget 2 }",
          "  'labdisks' { Initialize-FsxnLabDisk }",
          "}",
        ])
      }
    }]
  })
}

resource "aws_ssm_document" "attach_luns" {
  name            = "${var.name_prefix}-AttachLuns"
  document_type   = "Automation"
  document_format = "YAML"
  content = templatefile("${path.module}/../ssm/attach-luns.automation.yaml.tftpl", {
    automation_role_arn = aws_iam_role.automation.arn
    function_name       = aws_lambda_function.orchestrator.function_name
    guest_document      = aws_ssm_document.guest_attach.name
    log_group           = aws_cloudwatch_log_group.guest.name
    invoker             = file("${path.module}/../ssm/invoke_orchestrator.py")
  })
}

# DRS post-launch action (SSM_COMMAND, runs on the launched instance). DRS has no documented
# "launched instance ID" value for Automation parameters (lab finding L-11), so the instance reads its
# own ID from IMDS, starts the Automation and returns its result, so DRS marks the launch accordingly.
resource "aws_ssm_document" "post_launch_trigger" {
  name            = "${var.name_prefix}-PostLaunchTrigger"
  document_type   = "Command"
  document_format = "JSON"
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "DRS post-launch: start ${aws_ssm_document.attach_luns.name} for this instance and wait for it."
    mainSteps = [{
      action = "aws:runPowerShellScript"
      name   = "trigger"
      inputs = {
        timeoutSeconds = "3600"
        # The replica's persistent logins are retried by the kernel initiator from boot with the old
        # IQN (lab incident L-17). Remove them and reboot (exit 3010 -> SSM reboots and re-runs this
        # script) before the Automation starts, so the trigger survives and no stale login exists.
        runCommand = concat(local.guest_preamble, [
          "if ((Clear-FsxnPersistentTarget) -gt 0) { Write-FsxnLog 'trigger: inherited persistent logins removed; rebooting while isolated'; exit 3010 }",
          "$iid = Get-FsxnImdsInstanceId; $region = Get-FsxnImds 'placement/region'",
          "Import-Module AWSPowerShell -ErrorAction SilentlyContinue",
          "$exec = Start-SSMAutomationExecution -DocumentName '${aws_ssm_document.attach_luns.name}' -Parameter @{ InstanceId = [string]$iid } -Region $region",
          "Write-Output \"started automation $exec for $iid\"",
          "do { Start-Sleep -Seconds 15; $e = Get-SSMAutomationExecution -AutomationExecutionId $exec -Region $region } while ($e.AutomationExecutionStatus -in 'Pending', 'InProgress', 'Waiting')",
          "Write-Output \"automation $exec finished: $($e.AutomationExecutionStatus) $($e.FailureMessage)\"",
          "if ($e.AutomationExecutionStatus -ne 'Success') { exit 1 }",
        ])
      }
    }]
  })
}
