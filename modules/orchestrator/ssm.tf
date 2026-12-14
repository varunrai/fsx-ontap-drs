locals {
  guest_lib = file("${path.module}/../../src/guest/FsxnDr.ps1")

  # Every guest document installs the current library, so a replica never runs a stale copy from C:.
  # A copy of these locals lives in examples/lab/ssm.tf (lab_setup document); keep them in sync.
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
  tags            = local.tags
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

# #153: convert a source to boot login. Installs the FsxnBootLogin startup task from the current logins (it logs in
# without persistence, only on this instance ID), then removes the saved logins, so a DRS copy inherits none and needs
# no reboot while isolated. The live sessions stay up. onboard.sh --boot-login runs it; it is safe to rerun.
resource "aws_ssm_document" "source_boot_login" {
  name            = "${var.name_prefix}-SourceBootLogin"
  document_type   = "Command"
  document_format = "JSON"
  tags            = local.tags
  content = jsonencode({
    schemaVersion = "2.2"
    description   = "Source server: log in to the FSxN iSCSI targets from a startup task instead of saved logins."
    mainSteps = [{
      action = "aws:runPowerShellScript"
      name   = "convert"
      inputs = {
        timeoutSeconds = "300"
        runCommand     = concat(local.guest_preamble, ["Convert-FsxnSourceToBootLogin"])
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
  tags            = local.tags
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

  # #317: only this deployment's hosts. Every drs-fsxn:host instance would include another deployment's, whose role
  # may write only its own prefix, so that association failed every 30 minutes. onboard.sh sets the tag.
  targets {
    key    = "tag:drs-fsxn:deployment"
    values = [var.name_prefix]
  }
}

resource "aws_ssm_document" "attach_luns" {
  name            = "${var.name_prefix}-AttachLuns"
  document_type   = "Automation"
  document_format = "YAML"
  tags            = local.tags
  content = templatefile("${path.module}/ssm/attach-luns.automation.yaml.tftpl", {
    automation_role_arn = aws_iam_role.automation.arn
    function_name       = aws_lambda_function.orchestrator.function_name
    guest_document      = aws_ssm_document.guest_attach.name
    log_group           = aws_cloudwatch_log_group.guest.name
    unpacker            = file("${path.module}/ssm/unpack_prepare.py")
  })
}

# DRS post-launch action (SSM_COMMAND, runs on the launched instance). DRS has no documented
# "launched instance ID" value for Automation parameters (lab finding L-11), so the instance reads its
# own ID from IMDS, starts the Automation and returns its result, so DRS marks the launch accordingly.
locals {
  post_launch_guard = split("\n", trimspace(templatefile("${path.module}/ssm/post-launch-guard.ps1.tftpl", {
    isolated_sg_name = aws_security_group.isolated.name
    isolated_sg_id   = aws_security_group.isolated.id
  })))
  # #150: the early trigger and DRS both run the trigger; the first run owns the attach, a later one waits for it.
  post_launch_once = split("\n", trimspace(file("${path.module}/ssm/post-launch-once.ps1")))
  # #200: the claim (CreateNew marker with the owner's process, once-per-instance takeover of a stale claim). Function
  # definition only; called after the guard and the reboot step.
  post_launch_claim = split("\n", trimspace(file("${path.module}/ssm/post-launch-claim.ps1")))
  # #163: start and watch the Automation through the AWS SDK instead of importing AWSPowerShell (44 to 47 s).
  # Function definitions only; first, because the once block's waiting path uses them.
  ssm_client = split("\n", trimspace(file("${path.module}/ssm/ssm-client.ps1")))
}

resource "aws_ssm_document" "post_launch_trigger" {
  name            = "${var.name_prefix}-PostLaunchTrigger"
  document_type   = "Command"
  document_format = "JSON"
  tags            = local.tags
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
        # The guard runs before the preamble (which writes to C:) so a refused run changes nothing.
        runCommand = concat(local.ssm_client, local.post_launch_once, local.post_launch_guard, local.guest_preamble, local.post_launch_claim, [
          # #200: a run taking over a stale claim skips this: the owner passed it, and the attach it may have started
          # has made new persistent logins that must not be removed.
          "if (-not $script:FsxnStaleClaim -and ((Clear-FsxnPersistentTarget) -gt 0)) { Write-FsxnLog 'trigger: inherited persistent logins removed; rebooting while isolated'; exit 3010 }",
          "$iid = Get-FsxnImdsInstanceId; $region = Get-FsxnImds 'placement/region'",
          "if ($onceMarker) { Enter-FsxnTriggerClaim $onceMarker }",
          "try { $exec = Start-FsxnAutomation -DocumentName '${aws_ssm_document.attach_luns.name}' -InstanceId ([string]$iid) -Region $region -ClientToken $script:FsxnClaimToken } catch { if ($onceMarker) { Remove-Item -Path $onceMarker -Force -ErrorAction SilentlyContinue }; throw }",
          "if ($onceMarker) { @{ executionId = [string]$exec; region = $region; at = (Get-Date).ToUniversalTime().ToString('o') } | ConvertTo-Json -Compress | Set-Content -Path $onceMarker -Encoding UTF8 }",
          "Write-Output \"started automation $exec for $iid\"",
          "do { Start-Sleep -Seconds 15; $e = Get-FsxnAutomation -ExecutionId $exec -Region $region } while ($e.Status -in 'Pending', 'InProgress', 'Waiting')",
          "Write-Output \"automation $exec finished: $($e.Status) $($e.FailureMessage)\"",
          "if ($e.Status -ne 'Success') { exit 1 }",
        ])
      }
    }]
  })
}

# #150: started by the orchestrator Lambda when an isolated DRS launch enters `running` (events.tf). It waits for DRS
# to register the recovery instance and for its SSM agent, then runs the same PostLaunchTrigger document that DRS runs
# about 6 minutes later. That later run finds this run's marker and only waits for its result. Any failure before the
# trigger starts aborts quietly: DRS's own post-launch action then does the attach as before.
resource "aws_ssm_document" "early_trigger" {
  name            = "${var.name_prefix}-EarlyTrigger"
  document_type   = "Automation"
  document_format = "JSON"
  tags            = local.tags
  content = jsonencode({
    schemaVersion = "0.3"
    description   = "Start the FSxN attach for a DRS launch as soon as its SSM agent is online (#150)."
    assumeRole    = "{{ AutomationAssumeRole }}"
    parameters = {
      InstanceId           = { type = "String", allowedPattern = "^i-[0-9a-f]{8,17}$" }
      AutomationAssumeRole = { type = "String", default = aws_iam_role.automation.arn }
    }
    mainSteps = [
      {
        name           = "WaitForDrsRecoveryInstance"
        action         = "aws:waitForAwsResourceProperty"
        timeoutSeconds = 900
        onFailure      = "Abort"
        inputs = {
          Service          = "drs"
          Api              = "DescribeRecoveryInstances"
          filters          = { recoveryInstanceIDs = ["{{ InstanceId }}"] }
          PropertySelector = "$.items[0].recoveryInstanceID"
          DesiredValues    = ["{{ InstanceId }}"]
        }
      },
      {
        name           = "WaitForSsmOnline"
        action         = "aws:waitForAwsResourceProperty"
        timeoutSeconds = 1800
        onFailure      = "Abort"
        inputs = {
          Service                       = "ssm"
          Api                           = "DescribeInstanceInformation"
          InstanceInformationFilterList = [{ key = "InstanceIds", valueSet = ["{{ InstanceId }}"] }]
          PropertySelector              = "$.InstanceInformationList[0].PingStatus"
          DesiredValues                 = ["Online"]
        }
      },
      {
        name           = "RunTrigger"
        action         = "aws:runCommand"
        timeoutSeconds = 3600
        isEnd          = true
        inputs = {
          DocumentName = aws_ssm_document.post_launch_trigger.name
          InstanceIds  = ["{{ InstanceId }}"]
          CloudWatchOutputConfig = {
            CloudWatchOutputEnabled = true
            CloudWatchLogGroupName  = aws_cloudwatch_log_group.guest.name
          }
        }
      },
    ]
  })
}

# #125: the backend registry the orchestrator reads in the registry form (file_systems). It names each file system's
# ONTAP endpoint, SVM, admin secret ARN (not the secret) and SSM prefix; see src/orchestrator/drs_fsxn/backends.py.
resource "aws_ssm_parameter" "backends" {
  count = local.registry_mode ? 1 : 0
  name  = local.backends_param
  type  = "String"
  # #317: Standard holds 4 KB (about 18 file systems); Intelligent-Tiering moves to Advanced only when it must
  tier = "Intelligent-Tiering"
  value = jsonencode({
    for k, b in local.backends : k => merge(
      { ontapHost = b.management_ip, secretArn = b.ontap_secret_arn, svm = b.svm_name, paramPrefix = b.param_prefix },
      b.file_system_id != "" ? { fsxId = b.file_system_id } : {},
    )
  })
  tags = local.tags
}
