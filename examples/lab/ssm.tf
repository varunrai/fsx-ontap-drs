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
        # The module's preamble installs the current guest library first (#328: no hand-kept copy).
        runCommand = concat(module.orchestrator.guest_preamble, [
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
