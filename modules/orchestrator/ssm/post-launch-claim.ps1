# Claim this instance's attach (#150, #200). Function definition only; the trigger calls it after the isolated-SG
# guard and after the reboot step. The marker is created atomically (CreateNew) with the owner's process id and
# start time, so a later run can tell a live owner from one that was killed before it started the attach.
# A stale owner (Wait-FsxnTriggerOwner returns) is replaced once per instance: the run that creates
# <marker>.takeover removes the stale marker and claims again; any other run waits for that run's attach.
function Enter-FsxnTriggerClaim([string]$Marker) {
  New-Item -ItemType Directory -Path (Split-Path $Marker) -Force | Out-Null
  $me = Get-Process -Id $PID
  $owner = @{ owner = @{ pid = $PID; startTicks = $me.StartTime.ToUniversalTime().Ticks }; at = (Get-Date).ToUniversalTime().ToString('o') } | ConvertTo-Json -Compress
  for ($try = 0; $try -lt 2; $try++) {
    try {
      $fs = [System.IO.File]::Open($Marker, 'CreateNew', 'Write')
      try { $b = [System.Text.Encoding]::UTF8.GetBytes($owner); $fs.Write($b, 0, $b.Length); $fs.Flush() } finally { $fs.Close() }
      return
    } catch {
      if (-not (Test-Path $Marker)) { throw }
    }
    Wait-FsxnTriggerOwner $Marker  # exits with the owner's result unless the owner is stale
    try { $t = [System.IO.File]::Open($Marker + '.takeover', 'CreateNew', 'Write'); $t.Close() } catch {
      Write-Output 'trigger: another run is taking over this instance; waiting for its attach'
      Wait-FsxnTriggerOwner $Marker
      Write-Output 'trigger: the takeover run started no attach'; exit 1
    }
    Write-Output 'trigger: taking over the stale claim'
    Remove-Item -Path $Marker -Force -ErrorAction SilentlyContinue
  }
  Write-Output 'trigger: could not claim this instance'; exit 1
}
