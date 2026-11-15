locals {
  guest_lib = file("${path.module}/../../src/guest/FsxnDr.ps1")

  # Every guest document installs the current library, so a replica never runs a stale copy from C:.
  # Copy of the locals in modules/orchestrator/ssm.tf, for the lab-only lab_setup document; keep in sync.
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
