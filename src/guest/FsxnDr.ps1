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
#>

$script:FsxnDrRoot = 'C:\ProgramData\FsxnDr'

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
function Set-FsxnInitiatorIqn {
    param([Parameter(Mandatory)][string]$Iqn)
    Set-Service -Name MSiSCSI -StartupType Automatic
    Start-Service -Name MSiSCSI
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
    # Tolerates one unreachable endpoint (G-16: FSxN node in the failed AZ); requires at least one session.
    param([Parameter(Mandatory)][string[]]$Targets, [int]$SessionsPerTarget = 2)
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
                        -IsMultipathEnabled $true -IsPersistent $true -ErrorAction Stop | Out-Null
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

function Invoke-FsxnIdentity {
    # Runs while the instance is still in the isolated SG (no iSCSI egress).
    param([Parameter(Mandatory)][string]$PlanB64)
    $plan = ConvertFrom-FsxnPlan -PlanB64 $PlanB64
    Assert-FsxnPlanTarget -Plan $plan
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
    Connect-FsxnTarget -Targets @($plan.targets) -SessionsPerTarget ([int]$plan.sessionsPerTarget)
}

function Invoke-FsxnAttach {
    param([Parameter(Mandatory)][string]$PlanB64)
    $plan = ConvertFrom-FsxnPlan -PlanB64 $PlanB64
    Assert-FsxnPlanTarget -Plan $plan
    if ((Get-FsxnInitiatorIqn) -ne $plan.iqn) { throw "IQN is not $($plan.iqn); identity phase did not run" }
    Assert-FsxnMpio
    Connect-FsxnTarget -Targets @($plan.targets) -SessionsPerTarget ([int]$plan.sessionsPerTarget)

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
