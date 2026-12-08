# Claim this instance's attach (#150, #200). Function definition only; the trigger calls it after the isolated-SG
# guard and after the reboot step. The marker is created atomically (CreateNew) with the owner's process id and
# start time and a ClientToken for StartAutomationExecution, so a later run can tell a live owner from one that was
# killed, and a run that takes over starts the Automation with the same token: if the dead owner already started
# it, SSM returns that execution instead of starting a second attach. Sets $script:FsxnClaimToken.
# A stale owner (Wait-FsxnTriggerOwner returns) is replaced once per instance: the run that creates
# <marker>.takeover stops the stale owner if it still runs, removes its marker and claims again with its token; any
# other run waits for that run's attach. Manual retry after a failed attach: delete <marker> and <marker>.takeover.
function Enter-FsxnTriggerClaim([string]$Marker) {
  New-Item -ItemType Directory -Path (Split-Path $Marker) -Force | Out-Null
  $me = Get-Process -Id $PID
  $token = [guid]::NewGuid().ToString()
  for ($try = 0; $try -lt 2; $try++) {
    $owner = @{ owner = @{ pid = $PID; startTicks = $me.StartTime.ToUniversalTime().Ticks }; token = $token; at = (Get-Date).ToUniversalTime().ToString('o') } | ConvertTo-Json -Compress
    try {
      $fs = [System.IO.File]::Open($Marker, 'CreateNew', 'Write')
      try { $b = [System.Text.Encoding]::UTF8.GetBytes($owner); $fs.Write($b, 0, $b.Length); $fs.Flush() } finally { $fs.Close() }
      $script:FsxnClaimToken = $token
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
    $old = $null
    try { $old = Get-Content -Path $Marker -Raw -ErrorAction Stop | ConvertFrom-Json } catch { }
    if ($old -and $old.token) { $token = [string]$old.token }  # same token: an attach the owner started is returned
    if ($old -and $old.owner -and $old.owner.pid) {  # a hung owner must not carry on after the takeover
      $p = Get-Process -Id ([int]$old.owner.pid) -ErrorAction SilentlyContinue
      try { if ($p -and $p.StartTime.ToUniversalTime().Ticks -eq [long]$old.owner.startTicks) { Stop-Process -Id $p.Id -Force -ErrorAction Stop; Write-Output "trigger: stopped the stale owner (pid $($p.Id))" } } catch { }
    }
    Write-Output 'trigger: taking over the stale claim'
    for ($i = 0; $i -lt 10; $i++) {  # a reader can hold the file open for a moment
      try { Remove-Item -Path $Marker -Force -ErrorAction Stop; break } catch { if (-not (Test-Path $Marker)) { break }; Start-Sleep -Milliseconds 500 }
    }
  }
  Write-Output 'trigger: could not claim this instance'; exit 1
}
