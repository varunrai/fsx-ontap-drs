# Once per instance (#150): the early trigger and DRS's post-launch action both run this document. The run that
# creates C:\ProgramData\FsxnDr\trigger\<instance-id>.json owns the attach; a later run finds it, waits for that
# attach and returns its result, changing nothing. This block runs before the isolated-SG guard because by then the
# owner may have moved the instance out of the isolated group; only a guarded run on this instance writes the file.
function Wait-FsxnTriggerOwner([string]$Marker) {
  $m = $null
  for ($i = 0; $i -lt 90; $i++) {
    try { $m = Get-Content -Path $Marker -Raw -ErrorAction Stop | ConvertFrom-Json } catch { $m = $null }
    if ($m -and $m.executionId) { break }
    Start-Sleep -Seconds 10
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
