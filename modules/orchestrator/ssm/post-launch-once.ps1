# Once per instance (#150): the early trigger and DRS's post-launch action both run this document. The run that
# creates C:\ProgramData\FsxnDr\trigger\<instance-id>.json owns the attach; a later run finds it, waits for that
# attach and returns its result, changing nothing. This block runs before the isolated-SG guard because by then the
# owner may have moved the instance out of the isolated group; only a guarded run on this instance writes the file.
# #200: an owner killed before it wrote executionId (lab run 9: an SSM agent update restarted the agent 5 s after the
# claim) must not block the attach. Waiting returns (instead of exiting) when the owner is stale and sets
# $script:FsxnStaleClaim (the owner already passed the reboot step, so the taker skips it); the guarded claim step
# (post-launch-claim.ps1) then takes over once per instance, reusing the owner's ClientToken so an attach the owner
# already started is returned, not started twice.
$script:FsxnOnceTries = 90          # waits of FsxnOnceSleep seconds for the owner's executionId (15 minutes)
$script:FsxnOnceSleep = 10
$script:FsxnOnceOwnerMaxAge = 600   # an owner alive this long without an attach counts as stale
$script:FsxnOnceLegacyMaxAge = 180  # a marker without owner details (older document version) after this long
$script:FsxnStaleClaim = $false
function Test-FsxnTriggerOwnerStale([string]$Marker, $m) {
  if (Test-Path ($Marker + '.takeover')) { return $false }  # another run took over once already: wait for it
  try { $age = ((Get-Date).ToUniversalTime() - (Get-Item -Path $Marker -ErrorAction Stop).LastWriteTimeUtc).TotalSeconds } catch { return $false }
  if ($m -and $m.owner -and $m.owner.pid) {
    $p = Get-Process -Id ([int]$m.owner.pid) -ErrorAction SilentlyContinue
    if (-not $p) { return $true }
    try { if ($p.StartTime.ToUniversalTime().Ticks -ne [long]$m.owner.startTicks) { return $true } } catch { }
    return ($age -gt $script:FsxnOnceOwnerMaxAge)
  }
  return ($age -gt $script:FsxnOnceLegacyMaxAge)
}
function Wait-FsxnTriggerOwner([string]$Marker) {
  $m = $null
  for ($i = 0; $i -lt $script:FsxnOnceTries; $i++) {
    try { $m = Get-Content -Path $Marker -Raw -ErrorAction Stop | ConvertFrom-Json } catch { $m = $null }
    if ($m -and $m.executionId) { break }
    if (Test-FsxnTriggerOwnerStale $Marker $m) { $script:FsxnStaleClaim = $true; Write-Output 'trigger: the run that claimed this instance is gone without recording an attach'; return }
    Start-Sleep -Seconds $script:FsxnOnceSleep
  }
  if (-not ($m -and $m.executionId)) { Write-Output 'trigger: another run owns this instance but started no attach within 15 minutes'; exit 1 }
  Write-Output "trigger: attach $($m.executionId) was started by another run; waiting for it"
  # #163: Get-FsxnAutomation (ssm-client.ps1) uses the SDK, so this run does not load AWSPowerShell while the attach runs.
  do {
    $e = Get-FsxnAutomation -ExecutionId $m.executionId -Region $m.region
    if ($e.Status -in 'Pending', 'InProgress', 'Waiting') { Start-Sleep -Seconds 15 }
  } while ($e.Status -in 'Pending', 'InProgress', 'Waiting')
  Write-Output "automation $($m.executionId) finished: $($e.Status) $($e.FailureMessage)"
  if ($e.Status -ne 'Success') { exit 1 }
  exit 0
}
$onceHdr = @{}
try { $onceTok = Invoke-RestMethod -Method Put -Uri 'http://169.254.169.254/latest/api/token' -Headers @{ 'X-aws-ec2-metadata-token-ttl-seconds' = '60' } -TimeoutSec 5; $onceHdr = @{ 'X-aws-ec2-metadata-token' = $onceTok } } catch { }
$onceIid = ''
try { $onceIid = ([string](Invoke-RestMethod -Uri 'http://169.254.169.254/latest/meta-data/instance-id' -Headers $onceHdr -TimeoutSec 5)).Trim() } catch { }
$onceMarker = ''
if ($onceIid -match '^i-[0-9a-f]{8,17}$') { $onceMarker = 'C:\ProgramData\FsxnDr\trigger\' + $onceIid + '.json' }
if ($onceMarker -and (Test-Path $onceMarker)) { Wait-FsxnTriggerOwner $onceMarker }
