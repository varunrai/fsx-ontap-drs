#Requires -Version 5.1
<#
.SYNOPSIS
    FSxN + AWS DRS guest library (dot-source), used by the DRS post-launch action.

.DESCRIPTION
    Phases, run by the SSM Automation in this order:
      identity - clear inherited persistent logins, set the unique IQN, restart MSiSCSI (still NO iSCSI network)
      login    - (after the orchestrator opened iSCSI) log in; the orchestrator then verifies the sessions
      attach   - online disks, enforce letters, restart services
    The production source server needs no changes: safety comes from the isolated launch security
    group, IQN-per-instance and IQN rotation on ONTAP (see docs/validation/evidence.md G-01/G-23).
    Optional (#153): Convert-FsxnSourceToBootLogin replaces the source's saved logins with a startup task that
    logs in only on the source's own instance ID, so a DRS copy needs no reboot while isolated.
#>

$script:FsxnDrRoot = 'C:\ProgramData\FsxnDr'
# The DRS replication agent; its post-convert step runs on every launched instance (#244).
$script:FsxnAgentRoot = 'C:\Program Files (x86)\AWS Replication Agent'

# ---------------------------------------------------------------- logging
function Write-FsxnLog {
    param([Parameter(Mandatory)][string]$Message, [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date -Format o), $Level, $Message
    Write-Output $line
    try {
        $logDir = "$script:FsxnDrRoot\logs"
        if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir -Force | Out-Null }
        Add-Content -Path "$logDir\fsxndr.log" -Value $line
    }
    catch { Write-Verbose "log write failed: $_" }
}

# ------------------------------------------------------------- pure logic
function ConvertFrom-FsxnPlan {
    param([Parameter(Mandatory)][string]$PlanB64)
    $json = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($PlanB64))
    $plan = $json | ConvertFrom-Json
    foreach ($k in 'schema', 'mode', 'instanceId', 'iqn', 'targets', 'disks') {
        if ($null -eq $plan.$k) { throw "plan is missing '$k'" }
    }
    if ($plan.schema -ne 2) { throw "unsupported plan schema '$($plan.schema)'" }
    if ($plan.mode -notin 'drill', 'recovery') { throw "unsupported plan mode '$($plan.mode)'" }
    if ($plan.iqn -notmatch '^iqn\.\d{4}-\d{2}\.[a-z0-9.\-]+:[a-z0-9.\-:]+$') { throw "invalid IQN '$($plan.iqn)'" }
    foreach ($t in @($plan.targets)) { if ($t -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "invalid target '$t'" } }
    if (@($plan.disks).Count -eq 0) { throw 'plan has no disks' }
    return $plan
}

function Test-FsxnDiskSerial {
    # ONTAP LUN serial == Windows SerialNumber; fall back to the NAA id (600a0980 + hex(serial)) in UniqueId.
    param([Parameter(Mandatory)]$Disk, [Parameter(Mandatory)][string]$Serial)
    if ($Disk.SerialNumber -and $Disk.SerialNumber.Trim() -ceq $Serial) { return $true }
    $hex = -join ([System.Text.Encoding]::ASCII.GetBytes($Serial) | ForEach-Object { $_.ToString('x2') })
    return [bool]($Disk.UniqueId -and $Disk.UniqueId.ToLower().Contains("600a0980$hex"))
}

function Get-FsxnLetterPlan {
    <#
      Compute drive-letter operations so labelled volumes get their desired letters.
      Current: objects with Label and Letter for volumes on the plan's disks.
      Desired: hashtable label -> letter. UsedElsewhere: letters owned by other disks (conflict = error).
      Returns @{ Remove = @(letters); Assign = @(@{Label; Letter}) }; removals run first so swaps work.
    #>
    param([object[]]$Current = @(), [hashtable]$Desired = @{}, [string[]]$UsedElsewhere = @())
    $remove = [System.Collections.Generic.List[string]]::new()
    $assign = [System.Collections.Generic.List[object]]::new()
    foreach ($label in ($Desired.Keys | Sort-Object)) {
        $want = "$($Desired[$label])".ToUpper()
        $vol = @($Current | Where-Object { $_.Label -eq $label })
        if ($vol.Count -ne 1) { throw "expected exactly one volume labelled '$label', found $($vol.Count)" }
        if ("$($vol[0].Letter)".ToUpper() -eq $want) { continue }
        if ($UsedElsewhere -contains $want) { throw "drive letter $want is used by a non-FSxN volume" }
        if ($vol[0].Letter) { $remove.Add("$($vol[0].Letter)".ToUpper()) }
        if (@($Current | Where-Object { "$($_.Letter)".ToUpper() -eq $want -and $_.Label -ne $label }).Count) {
            $remove.Add($want)
        }
        $assign.Add(@{ Label = $label; Letter = $want })
    }
    return @{ Remove = @($remove | Select-Object -Unique); Assign = @($assign) }
}

function ConvertFrom-FsxnPersistentTargetList {
    # Parse `iscsicli ListPersistentTargets` output into objects usable by RemovePersistentTarget.
    param([string[]]$Lines = @())
    $out = [System.Collections.Generic.List[object]]::new()
    $cur = $null
    foreach ($line in $Lines) {
        if ($line -match '^\s*Target Name\s*:\s*(\S+)') {
            if ($cur) { $out.Add([pscustomobject]$cur) }
            $cur = [ordered]@{ TargetName = $Matches[1]; Address = $null; Socket = $null; InitiatorName = $null; Port = '*' }
        }
        elseif ($cur -and $line -match '^\s*Address and Socket\s*:\s*(\S+)\s+(\d+)') { $cur.Address = $Matches[1]; $cur.Socket = $Matches[2] }
        elseif ($cur -and $line -match '^\s*Initiator Name\s*:\s*(\S+)') { $cur.InitiatorName = $Matches[1] }
        elseif ($cur -and $line -match '^\s*Port Number\s*:\s*(\d+)') { $cur.Port = $Matches[1] }
    }
    if ($cur) { $out.Add([pscustomobject]$cur) }
    return @($out)
}

# --------------------------------------------------------------- platform
function Get-FsxnImds {
    # IMDSv2 metadata with retry (IMDS can be briefly unavailable right after a reboot).
    param([Parameter(Mandatory)][string]$Path)
    for ($i = 0; $i -lt 10; $i++) {
        try {
            $token = Invoke-RestMethod -Method Put -Uri 'http://169.254.169.254/latest/api/token' `
                -Headers @{ 'X-aws-ec2-metadata-token-ttl-seconds' = '300' } -TimeoutSec 5
            return ([string](Invoke-RestMethod -Uri "http://169.254.169.254/latest/meta-data/$Path" `
                        -Headers @{ 'X-aws-ec2-metadata-token' = $token } -TimeoutSec 5)).Trim()
        }
        catch { Start-Sleep -Seconds 3 }
    }
    throw "IMDS $Path unavailable"
}

function Get-FsxnImdsInstanceId { Get-FsxnImds 'instance-id' }

function Get-FsxnLocalIPv4 {
    (Get-NetIPAddress -AddressFamily IPv4 |
        Where-Object { $_.IPAddress -ne '127.0.0.1' -and $_.PrefixOrigin -in 'Dhcp', 'Manual' } |
        Sort-Object InterfaceIndex | Select-Object -First 1).IPAddress
}

function Get-FsxnIscsiDisk {
    @(Get-Disk | Where-Object { $_.BusType -eq 'iSCSI' -or $_.FriendlyName -like 'NETAPP*' })
}

function Get-FsxnInitiatorIqn {
    (Get-InitiatorPort | Where-Object { $_.ConnectionType -eq 'iSCSI' } | Select-Object -First 1).NodeAddress
}

function Assert-FsxnPlanTarget {
    param([Parameter(Mandatory)]$Plan)
    $iid = Get-FsxnImdsInstanceId
    if ($iid -ne $Plan.instanceId) { throw "plan is for $($Plan.instanceId), this is $iid" }
}

# ---------------------------------------------------------------- iSCSI
function Start-FsxnIscsiService {
    Set-Service -Name MSiSCSI -StartupType Automatic
    Start-Service -Name MSiSCSI
}

function Set-FsxnInitiatorIqn {
    param([Parameter(Mandatory)][string]$Iqn)
    Start-FsxnIscsiService
    $current = Get-FsxnInitiatorIqn
    if (-not $current) { throw 'no iSCSI initiator port found' }
    if ($current -ne $Iqn) {
        Write-FsxnLog "changing initiator IQN $current -> $Iqn"
        Set-InitiatorPort -NodeAddress $current -NewNodeAddress $Iqn
    }
    if ((Get-FsxnInitiatorIqn) -ne $Iqn) { throw "IQN change did not take effect" }
}

function Connect-FsxnTarget {
    # Persistent logins are safe: the IQN is unique to this instance and only ONTAP decides what it sees.
    # -Persistent:$false for hosts that log in from the FsxnBootLogin startup task instead (#153): a DRS copy of
    # such a host inherits no saved logins and needs no reboot while isolated.
    # Tolerates one unreachable endpoint (G-16: FSxN node in the failed AZ); requires at least one session.
    param([Parameter(Mandatory)][string[]]$Targets, [int]$SessionsPerTarget = 2, [bool]$Persistent = $true)
    $local = Get-FsxnLocalIPv4
    foreach ($t in $Targets) {
        $existing = Get-IscsiTargetPortal | Where-Object { $_.TargetPortalAddress -eq $t }
        # An inherited portal not bound to this instance's address never rediscovers targets (#73): recreate it.
        if ($existing -and $existing.InitiatorPortalAddress -ne $local) {
            try { Remove-IscsiTargetPortal -TargetPortalAddress $t -Confirm:$false -ErrorAction Stop }
            catch { Write-FsxnLog "portal $t could not be removed: $_" 'WARN' }
            $existing = $null
        }
        if (-not $existing) {
            try { New-IscsiTargetPortal -TargetPortalAddress $t -TargetPortalPortNumber 3260 -InitiatorPortalAddress $local -ErrorAction Stop | Out-Null }
            catch { Write-FsxnLog "portal $t unreachable: $_" 'WARN' }
        }
    }
    Update-IscsiTarget -ErrorAction SilentlyContinue | Out-Null
    if (-not @(Get-IscsiTarget -ErrorAction SilentlyContinue).Count) {
        foreach ($p in @(Get-IscsiTargetPortal)) { Update-IscsiTargetPortal -TargetPortalAddress $p.TargetPortalAddress -ErrorAction SilentlyContinue }
    }
    # Get-IscsiTarget lists the SVM target once per discovery path; de-duplicate.
    foreach ($node in @(Get-IscsiTarget | Select-Object -ExpandProperty NodeAddress -Unique)) {
        foreach ($t in $Targets) {
            $have = @(Get-IscsiConnection -ErrorAction SilentlyContinue | Where-Object { $_.TargetAddress -eq $t }).Count
            for ($i = $have; $i -lt $SessionsPerTarget; $i++) {
                try {
                    Connect-IscsiTarget -NodeAddress $node -TargetPortalAddress $t -InitiatorPortalAddress $local `
                        -IsMultipathEnabled $true -IsPersistent $Persistent -ErrorAction Stop | Out-Null
                }
                catch { Write-FsxnLog "login $t failed: $_" 'WARN'; break }
            }
        }
    }
    $total = @(Get-IscsiConnection -ErrorAction SilentlyContinue).Count
    if ($total -eq 0) { throw 'no iSCSI sessions could be established' }
    Write-FsxnLog "iSCSI connections: $total"
}

function Clear-FsxnPersistentTarget {
    # The replica inherits the source's persistent logins (lab finding L-14). Remove them while the
    # instance is still isolated; attach re-creates exactly SessionsPerTarget logins with the new IQN.
    $entries = ConvertFrom-FsxnPersistentTargetList -Lines @(& iscsicli.exe ListPersistentTargets)
    foreach ($e in $entries) {
        & iscsicli.exe RemovePersistentTarget $e.InitiatorName $e.TargetName $e.Port $e.Address $e.Socket | Out-Null
    }
    $left = @(ConvertFrom-FsxnPersistentTargetList -Lines @(& iscsicli.exe ListPersistentTargets)).Count
    if ($left -gt 0) { throw "$left persistent iSCSI target(s) could not be removed" }
    if ($entries.Count) { Write-FsxnLog "removed $($entries.Count) inherited persistent iSCSI target(s)" }
    return $entries.Count
}

# ---------------------------------------------------------- boot login (#153)
# A source with saved (persistent) logins hands them to every DRS copy, and the copy must reboot while isolated
# to drop them (L-17). A source converted to boot login keeps none: a SYSTEM startup task logs in, without
# persistence, only when the IMDS instance ID is the one in boot-login.json. A copy has another instance ID, so it
# boots with no iSCSI login at all. The instance-ID check is a safety control; treat changes to it like the fencing.
$script:FsxnBootLoginTask = 'FsxnBootLogin'
function Get-FsxnBootLoginConfigPath { Join-Path $script:FsxnDrRoot 'boot-login.json' }

function Test-FsxnBootLoginAllowed {
    # Pure decision: log in only for a non-empty, exact instance-ID match.
    param([string]$ConfigInstanceId, [string]$ImdsInstanceId)
    return [bool]($ConfigInstanceId -and $ImdsInstanceId -and ($ConfigInstanceId -ceq $ImdsInstanceId))
}

function Write-FsxnBootLoginConfig {
    param([Parameter(Mandatory)][string]$InstanceId, [Parameter(Mandatory)][string[]]$Targets, [int]$SessionsPerTarget = 2)
    if ($InstanceId -notmatch '^i-[0-9a-f]{8,17}$') { throw "invalid instance id '$InstanceId'" }
    foreach ($t in $Targets) { if ($t -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw "invalid target '$t'" } }
    $cfg = [ordered]@{ v = 1; instanceId = $InstanceId; targets = @($Targets); sessionsPerTarget = $SessionsPerTarget
        updatedAt = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ') }
    if (-not (Test-Path $script:FsxnDrRoot)) { New-Item -ItemType Directory -Path $script:FsxnDrRoot -Force | Out-Null }
    $cfg | ConvertTo-Json -Compress | Set-Content -Path (Get-FsxnBootLoginConfigPath) -Encoding UTF8
}

function Read-FsxnBootLoginConfig {
    $path = Get-FsxnBootLoginConfigPath
    if (-not (Test-Path $path)) { return $null }
    return (Get-Content -Path $path -Raw | ConvertFrom-Json)
}

function Install-FsxnBootLogin {
    # Writes the config and registers the startup task. The library itself is rewritten to C:\ProgramData\FsxnDr by
    # every document that uses it, so the task always runs the deployed version.
    param([Parameter(Mandatory)][string]$InstanceId, [Parameter(Mandatory)][string[]]$Targets, [int]$SessionsPerTarget = 2)
    Write-FsxnBootLoginConfig -InstanceId $InstanceId -Targets $Targets -SessionsPerTarget $SessionsPerTarget
    $lib = Join-Path $script:FsxnDrRoot 'FsxnDr.ps1'
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument "-NoProfile -ExecutionPolicy Bypass -Command `". '$lib'; Invoke-FsxnBootLogin`""
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
    Register-ScheduledTask -TaskName $script:FsxnBootLoginTask -Action $action -Trigger $trigger -Settings $settings `
        -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
    Write-FsxnLog "boot login installed for $InstanceId ($($Targets -join ','), $SessionsPerTarget per target)"
}

function Invoke-FsxnBootLogin {
    # The startup task. Never throws: a failure leaves the host without its LUNs, which is safe, and is logged.
    param([int]$Attempts = 6, [int]$DelaySec = 10)
    try {
        $cfg = Read-FsxnBootLoginConfig
        if (-not $cfg) { Write-FsxnLog 'boot login: no config; nothing to do'; return 'no-config' }
        try { $iid = Get-FsxnImdsInstanceId }
        catch { Write-FsxnLog "boot login: IMDS unavailable ($_); not logging in" 'WARN'; return 'no-imds' }
        if (-not (Test-FsxnBootLoginAllowed -ConfigInstanceId $cfg.instanceId -ImdsInstanceId $iid)) {
            Write-FsxnLog "boot login: this is $iid, config names $($cfg.instanceId); not logging in (a copy)"
            return 'declined'
        }
        Start-FsxnIscsiService
        for ($i = 1; $i -le $Attempts; $i++) {
            try {
                Connect-FsxnTarget -Targets @($cfg.targets) -SessionsPerTarget ([int]$cfg.sessionsPerTarget) -Persistent $false
                Write-FsxnLog "boot login: logged in as $(Get-FsxnInitiatorIqn) (attempt $i)"
                return 'logged-in'
            }
            catch { Write-FsxnLog "boot login: attempt $i failed: $_" 'WARN'; Start-Sleep -Seconds $DelaySec }
        }
        Write-FsxnLog 'boot login: no session after all attempts' 'ERROR'
        return 'failed'
    }
    catch { Write-FsxnLog "boot login: $_" 'ERROR'; return 'failed' }
}

function Get-FsxnBootLoginTarget {
    # Targets and sessions per target of the current logins (portal address -> connection count).
    param([object[]]$Connections = @())
    $groups = @($Connections | Where-Object { $_.TargetAddress } | Group-Object TargetAddress)
    if (-not $groups.Count) { throw 'no iSCSI connections: log in first, then convert' }
    return @{ Targets = @($groups | ForEach-Object { $_.Name } | Sort-Object)
        SessionsPerTarget = [int](($groups | Measure-Object -Property Count -Maximum).Maximum) }
}

function Convert-FsxnSourceToBootLogin {
    # Onboarding (#153): install the startup task from the current logins, then remove the saved logins. The live
    # sessions stay up; only what Windows replays at boot changes. Returns a JSON summary for onboard.sh.
    $iid = Get-FsxnImdsInstanceId
    $t = Get-FsxnBootLoginTarget -Connections @(Get-IscsiConnection -ErrorAction SilentlyContinue)
    Install-FsxnBootLogin -InstanceId $iid -Targets $t.Targets -SessionsPerTarget $t.SessionsPerTarget
    # Clear-FsxnPersistentTarget also emits its log line; keep only the count.
    $removed = [int](@(Clear-FsxnPersistentTarget) | Where-Object { $_ -is [int] } | Select-Object -Last 1)
    $left = @(ConvertFrom-FsxnPersistentTargetList -Lines @(& iscsicli.exe ListPersistentTargets)).Count
    $task = [bool](Get-ScheduledTask -TaskName $script:FsxnBootLoginTask -ErrorAction SilentlyContinue)
    [ordered]@{ instanceId = $iid; targets = $t.Targets; sessionsPerTarget = $t.SessionsPerTarget
        removedPersistent = $removed; persistentLeft = $left; taskRegistered = $task
        connections = @(Get-IscsiConnection -ErrorAction SilentlyContinue).Count } | ConvertTo-Json -Compress
}

function Assert-FsxnMpio {
    if (-not (Get-Command Get-MSDSMSupportedHW -ErrorAction SilentlyContinue)) { throw 'MPIO feature not installed' }
    $hw = Get-MSDSMSupportedHW | Where-Object { $_.VendorId -eq 'MSFT2005' -and $_.ProductId -eq 'iSCSIBusType_0x9' }
    if (-not $hw) { throw 'MSDSM is not claiming iSCSI devices (Enable-MSDSMAutomaticClaim -BusType iSCSI + reboot)' }
}

# ---------------------------------------------------------------- disks
function Wait-FsxnDisk {
    param([Parameter(Mandatory)][string[]]$Serials, [int]$TimeoutSec = 180)
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
        Update-HostStorageCache
        $disks = Get-FsxnIscsiDisk
        $map = @{}
        foreach ($s in $Serials) {
            $m = @($disks | Where-Object { Test-FsxnDiskSerial -Disk $_ -Serial $s })
            if ($m.Count -eq 1) { $map[$s] = $m[0] }
            elseif ($m.Count -gt 1) { throw "serial $s matches $($m.Count) disks (MPIO not claiming?)" }
        }
        if ($map.Count -eq $Serials.Count) { return $map }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    throw "disks not visible after ${TimeoutSec}s: $(($Serials | Where-Object { -not $map.ContainsKey($_) }) -join ',')"
}

function Set-FsxnVolumeLetter {
    # G-10: Windows normally restores letters from MountedDevices (same partition GUIDs on clones and
    # recovered LUNs). Optional host-record 'volumes' {label: letter} enforces them explicitly.
    param([Parameter(Mandatory)][object[]]$Disks, $Desired)
    if (-not $Desired) { return }
    $want = @{}
    foreach ($p in $Desired.PSObject.Properties) { $want[$p.Name] = $p.Value }
    if ($want.Count -eq 0) { return }
    $numbers = @($Disks | ForEach-Object { $_.Number })
    $current = foreach ($n in $numbers) {
        foreach ($part in @(Get-Partition -DiskNumber $n | Where-Object { $_.Type -ne 'Reserved' })) {
            $vol = $part | Get-Volume -ErrorAction SilentlyContinue
            if ($vol) {
                [pscustomobject]@{ Label = $vol.FileSystemLabel; Letter = "$($part.DriveLetter)".Trim([char]0); Disk = $n; Part = $part.PartitionNumber }
            }
        }
    }
    $elsewhere = @(Get-Partition | Where-Object { $_.DiskNumber -notin $numbers -and $_.DriveLetter } |
            ForEach-Object { "$($_.DriveLetter)" })
    $ops = Get-FsxnLetterPlan -Current @($current) -Desired $want -UsedElsewhere $elsewhere
    foreach ($l in $ops.Remove) {
        $p = Get-Partition -DriveLetter $l
        Remove-PartitionAccessPath -DiskNumber $p.DiskNumber -PartitionNumber $p.PartitionNumber -AccessPath "${l}:\"
    }
    foreach ($a in $ops.Assign) {
        $c = $current | Where-Object { $_.Label -eq $a.Label }
        Set-Partition -DiskNumber $c.Disk -PartitionNumber $c.Part -NewDriveLetter $a.Letter
        Write-FsxnLog "volume '$($a.Label)' -> $($a.Letter):"
    }
}

function Restart-FsxnService {
    # G-06: services started at boot without their disks; restart them now that LUNs are online.
    param([string[]]$Services)
    foreach ($s in @($Services | Where-Object { $_ })) {
        $svc = Get-Service -Name $s -ErrorAction Stop
        if ($svc.Status -eq 'Running') { Restart-Service -Name $s -Force -ErrorAction Stop } else { Start-Service -Name $s -ErrorAction Stop }
        Write-FsxnLog "service $s (re)started"
    }
}

# ---------------------------------------------------------------- phases
# ------------------------------------------------------------------ status page disk report
function ConvertTo-FsxnDiskReport {
    <#
      Compact JSON for the status page: one entry per iSCSI disk (serial = ONTAP LUN serial) with its
      lettered partitions. Short keys keep 22+ disks under the 4 KB SSM Standard parameter limit.
      Disks: objects with Serial, Number, Size, Partitions (Letter, Label, Size, Free).
    #>
    param([object[]]$Disks = @(), [datetime]$Now = (Get-Date))
    $d = foreach ($disk in @($Disks | Sort-Object Number)) {
        $p = foreach ($part in @($disk.Partitions | Where-Object { $_.Letter })) {
            [ordered]@{ l = "$($part.Letter)".ToUpper(); lb = "$($part.Label)"; b = [int64]$part.Size; f = [int64]$part.Free }
        }
        [ordered]@{ s = "$($disk.Serial)"; n = [int]$disk.Number; b = [int64]$disk.Size; p = @($p) }
    }
    [ordered]@{ t = $Now.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'); d = @($d) } | ConvertTo-Json -Depth 5 -Compress
}

function Get-FsxnDiskReport {
    $disks = foreach ($disk in @(Get-FsxnIscsiDisk)) {
        $parts = foreach ($part in @(Get-Partition -DiskNumber $disk.Number -ErrorAction SilentlyContinue | Where-Object DriveLetter)) {
            $v = $part | Get-Volume
            [pscustomobject]@{ Letter = $part.DriveLetter; Label = $v.FileSystemLabel; Size = $v.Size; Free = $v.SizeRemaining }
        }
        [pscustomobject]@{ Serial = $disk.SerialNumber; Number = $disk.Number; Size = $disk.Size; Partitions = @($parts) }
    }
    ConvertTo-FsxnDiskReport -Disks @($disks)
}

function Publish-FsxnDiskReport {
    # Best effort, display only: a failure here must never fail an attach or a recovery.
    param([Parameter(Mandatory)][string]$Name)
    try {
        $json = Get-FsxnDiskReport
        $region = Get-FsxnImds 'placement/region'
        Import-Module AWSPowerShell -ErrorAction Stop
        Write-SSMParameter -Name $Name -Value $json -Type String -Overwrite $true -Tier Intelligent-Tiering -Region $region | Out-Null
        Write-FsxnLog "disk report published to $Name ($($json.Length) bytes)"
    }
    catch { Write-FsxnLog "disk report not published: $_" 'WARN' }
}

function Start-FsxnDiskReport {
    # Detached: AWSPowerShell import alone takes ~1 min, which must not lengthen the post-launch action (L-32).
    param([Parameter(Mandatory)][string]$Name)
    try {
        $lib = Join-Path $script:FsxnDrRoot 'FsxnDr.ps1'
        $cmd = ". '$lib'; Publish-FsxnDiskReport -Name '$Name'"
        $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -Command `"$cmd`""
        Register-ScheduledTask -TaskName 'FsxnDr-DiskReport' -Action $action -User 'SYSTEM' -RunLevel Highest -Force | Out-Null
        Start-ScheduledTask -TaskName 'FsxnDr-DiskReport'
        Write-FsxnLog "disk report scheduled for $Name"
    }
    catch { Write-FsxnLog "disk report not scheduled: $_" 'WARN' }
}

function Test-FsxnReplicationAgent { Test-Path -LiteralPath $script:FsxnAgentRoot }

function Get-FsxnPostConvertMarker {
    # DRS's post-convert step writes this file when it has finished on a launched instance, with that instance's
    # ID (lab run 11): about 40 s after boot on a FAST launch; on an OPTIMAL launch only after its own restart,
    # about 10 minutes after the first boot. The source itself has no such file.
    $f = Join-Path $script:FsxnAgentRoot 'post_launch_scripts_ran'
    if (Test-Path -LiteralPath $f) { return ([string](Get-Content -LiteralPath $f -Raw)).Trim() }
    return $null
}

function Wait-FsxnPostConvert {
    # #244: DRS's post-convert step resets the network adapter and restarts Windows a few minutes after an OPTIMAL
    # launch boots (L-42), which cut the attach off. Wait until it has finished on this instance; its restart
    # usually ends this command first, and the Automation runs the identity step once more after the reboot.
    # A marker with another instance's ID (copied from an earlier launch) does not count. Fails closed at the bound.
    param([Parameter(Mandatory)][string]$InstanceId, [int]$TimeoutSec = 900, [int]$PollSec = 10)
    if (-not (Test-FsxnReplicationAgent)) {
        Write-FsxnLog 'post-convert: no DRS replication agent on this instance; nothing to wait for'
        return 'no-agent'
    }
    $waited = 0
    while ($true) {
        $marker = Get-FsxnPostConvertMarker
        if ($marker -eq $InstanceId) {
            Write-FsxnLog "post-convert: complete on $InstanceId (waited $waited s)"
            return 'complete'
        }
        if ($waited -ge $TimeoutSec) { throw "post-convert did not finish in $TimeoutSec s (marker: '$marker')" }
        if ($waited % 60 -eq 0) {
            $svc = (Get-Service AwsReplicationPostConvertService -ErrorAction SilentlyContinue).Status
            Write-FsxnLog "post-convert: not finished on $InstanceId yet (service: $svc, marker: '$marker'), waited $waited of $TimeoutSec s"
        }
        Start-Sleep -Seconds $PollSec
        $waited += $PollSec
    }
}

function Invoke-FsxnIdentity {
    # Runs while the instance is still in the isolated SG (no iSCSI egress).
    param([Parameter(Mandatory)][string]$PlanB64)
    $plan = ConvertFrom-FsxnPlan -PlanB64 $PlanB64
    Assert-FsxnPlanTarget -Plan $plan
    # #244: nothing touches iSCSI until DRS's post-convert step has finished (its restart would cut the attach off).
    $bound = if ($plan.postConvertWaitSeconds) { [int]$plan.postConvertWaitSeconds } else { 900 }
    # Its log lines go to the step output (#266); only its status word is dropped.
    Wait-FsxnPostConvert -InstanceId $plan.instanceId -TimeoutSec $bound | Where-Object { $_ -notin 'complete', 'no-agent' }
    $current = Get-FsxnInitiatorIqn
    # Get-IscsiSession reports IsConnected=False for live MPIO sessions; connections are reliable (L-13).
    $connected = @(Get-IscsiConnection -ErrorAction SilentlyContinue)
    if ($connected.Count -gt 0 -and $current -ne $plan.iqn) {
        throw "G-01: $($connected.Count) iSCSI connection(s) as '$current' before the network was opened"
    }
    if ($plan.disableDnsRegistration) {
        Get-NetAdapter | Where-Object Status -eq 'Up' | Set-DnsClient -RegisterThisConnectionsAddress $false
        Write-FsxnLog 'G-11: dynamic DNS registration disabled (drill)'
    }
    # The post-launch trigger normally removed the persistent logins and rebooted already; renaming is
    # then safe without a reboot because nothing retries a login with the old name.
    $changed = $false
    if ($connected.Count -eq 0) {
        if ((Clear-FsxnPersistentTarget) -gt 0) { $changed = $true }
        if ((Get-FsxnInitiatorIqn) -ne $plan.iqn) { Set-FsxnInitiatorIqn -Iqn $plan.iqn }
    }
    if ((Get-FsxnInitiatorIqn) -ne $plan.iqn) { throw "IQN is '$(Get-FsxnInitiatorIqn)', expected $($plan.iqn)" }
    $left = @(ConvertFrom-FsxnPersistentTargetList -Lines @(& iscsicli.exe ListPersistentTargets)).Count
    if ($left -gt 0) { throw "$left persistent iSCSI target(s) present after identity phase" }
    if ($changed) {
        # Fallback if persistent logins were still present: the kernel initiator retries them with the
        # boot-time node name (lab incident L-17). Reboot while isolated; SSM re-runs this step.
        Write-FsxnLog "identity: persistent logins removed; rebooting to reset the kernel initiator (still isolated)"
        exit 3010
    }
    Write-FsxnLog "identity: mode=$($plan.mode) iqn=$($plan.iqn), 0 persistent targets, clean boot"
}

function Invoke-FsxnLogin {
    # Runs after OpenNetwork; the orchestrator verifies the resulting sessions before any disk work.
    param([Parameter(Mandatory)][string]$PlanB64)
    $plan = ConvertFrom-FsxnPlan -PlanB64 $PlanB64
    Assert-FsxnPlanTarget -Plan $plan
    if ((Get-FsxnInitiatorIqn) -ne $plan.iqn) { throw "IQN is not $($plan.iqn); identity phase did not run" }
    Assert-FsxnMpio
    Connect-FsxnTarget -Targets @($plan.targets) -SessionsPerTarget ([int]$plan.sessionsPerTarget) -Persistent (-not $plan.bootLogin)
}

function Test-FsxnAttachNamesThisInstance {
    # With boot login the attach logs in without persistence, so after a reboot only the startup task logs back in,
    # and only for the instance its config names. Both attach modes point it at this instance (#153, #166):
    # - recovery: the recovered server becomes the source, so the next reboot and the next recovery's copy find the
    #   right instance;
    # - drill: a drill must survive a reboot too. DRS's post-convert step restarts every OPTIMAL launch a few minutes
    #   after boot, which left a drill without its LUNs. It logs back in with its drill IQN, which sees only the
    #   drill igroup (clones); every other copy still declines.
    param([string]$Mode, [bool]$BootLogin)
    return [bool]($BootLogin -and $Mode -in @('drill', 'recovery'))
}

function Invoke-FsxnAttach {
    param([Parameter(Mandatory)][string]$PlanB64)
    $plan = ConvertFrom-FsxnPlan -PlanB64 $PlanB64
    Assert-FsxnPlanTarget -Plan $plan
    if ((Get-FsxnInitiatorIqn) -ne $plan.iqn) { throw "IQN is not $($plan.iqn); identity phase did not run" }
    Assert-FsxnMpio
    Connect-FsxnTarget -Targets @($plan.targets) -SessionsPerTarget ([int]$plan.sessionsPerTarget) -Persistent (-not $plan.bootLogin)
    if (Test-FsxnAttachNamesThisInstance -Mode $plan.mode -BootLogin ([bool]$plan.bootLogin)) {
        Install-FsxnBootLogin -InstanceId $plan.instanceId -Targets @($plan.targets) -SessionsPerTarget ([int]$plan.sessionsPerTarget)
    }

    $map = Wait-FsxnDisk -Serials @($plan.disks | ForEach-Object { $_.serial })
    foreach ($d in $map.Values) {
        if ($d.IsOffline) { Set-Disk -Number $d.Number -IsOffline $false }
        if ($d.IsReadOnly) { Set-Disk -Number $d.Number -IsReadOnly $false }
    }
    Set-FsxnVolumeLetter -Disks @($map.Values) -Desired $plan.volumes
    Restart-FsxnService -Services @($plan.services)

    $vols = foreach ($d in $map.Values) {
        Get-Partition -DiskNumber $d.Number | Where-Object DriveLetter | ForEach-Object {
            $v = $_ | Get-Volume; "$($_.DriveLetter):$($v.FileSystemLabel)"
        }
    }
    Write-FsxnLog "attach complete: mode=$($plan.mode) disks=$($map.Count) volumes=$($vols -join ',')"
    if ($plan.diskReportParam) { Start-FsxnDiskReport -Name $plan.diskReportParam }
}

# ------------------------------------------------------------------ lab
function Initialize-FsxnMpio {
    # Two passes: (1) install feature, (2) claim iSCSI + timers; the caller reboots after each.
    # No exit 3010: the SSM agent never completed the command after that reboot (lab finding).
    # Values follow AWS FSx for ONTAP Windows iSCSI guidance.
    Set-Service -Name MSiSCSI -StartupType Automatic
    Start-Service -Name MSiSCSI
    if (-not (Get-WindowsFeature Multipath-IO).Installed) {
        Install-WindowsFeature Multipath-IO | Out-Null
        Write-FsxnLog 'MPIO feature installed; reboot required, then run this step again'
        return
    }
    Enable-MSDSMAutomaticClaim -BusType iSCSI -Confirm:$false
    Set-MPIOSetting -NewPathRecoveryInterval 20 -CustomPathRecovery Enabled -NewPDORemovePeriod 30 `
        -NewDiskTimeout 60 -NewPathVerificationState Enabled | Out-Null
    Set-MSDSMGlobalDefaultLoadBalancePolicy -Policy RR
    Write-FsxnLog 'MSDSM iSCSI claim and MPIO timers configured; reboot required'
}

function Initialize-FsxnLabDisk {
    # Lab only: initialise RAW iSCSI disks as GPT/NTFS with the given letters and labels.
    param([string[]]$Letters = @('D', 'E', 'F'), [string[]]$Labels = @('DATA', 'LOGS', 'MISC'))
    $raw = @(Get-FsxnIscsiDisk | Where-Object { $_.PartitionStyle -eq 'RAW' } | Sort-Object Number)
    for ($i = 0; $i -lt $raw.Count; $i++) {
        $d = $raw[$i]
        Set-Disk -Number $d.Number -IsOffline $false
        Set-Disk -Number $d.Number -IsReadOnly $false
        Initialize-Disk -Number $d.Number -PartitionStyle GPT
        New-Partition -DiskNumber $d.Number -UseMaximumSize -DriveLetter $Letters[$i] |
            Format-Volume -FileSystem NTFS -NewFileSystemLabel $Labels[$i] -Confirm:$false | Out-Null
        Write-FsxnLog "lab disk $($d.Number) -> $($Letters[$i]): $($Labels[$i])"
    }
}
