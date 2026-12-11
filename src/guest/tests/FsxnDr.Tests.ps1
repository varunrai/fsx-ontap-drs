BeforeAll {
    . (Join-Path $PSScriptRoot '..' 'FsxnDr.ps1')
    function ConvertTo-B64($o) { [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($o | ConvertTo-Json -Depth 6))) }
}

Describe 'ConvertFrom-FsxnPlan' {
    BeforeEach {
        $script:good = @{ schema = 2; mode = 'drill'; instanceId = 'i-0b'; iqn = 'iqn.1991-05.com.microsoft:drill-0b'
            targets = @('10.0.1.10', '10.0.2.10'); disks = @(@{ serial = 'abc' }) }
    }
    It 'parses a valid plan' {
        (ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good)).mode | Should -Be 'drill'
    }
    It 'rejects old schema, unknown modes and empty disks' {
        $good.schema = 1
        { ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good) } | Should -Throw '*schema*'
        $good.schema = 2; $good.mode = 'noop'
        { ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good) } | Should -Throw '*unsupported plan mode*'
        $good.mode = 'drill'; $good.disks = @()
        { ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good) } | Should -Throw '*no disks*'
    }
    It 'rejects IQNs and targets that could inject commands' {
        $good.iqn = 'iqn.1991-05.com.microsoft:x; Remove-Item C:\'
        { ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good) } | Should -Throw '*invalid IQN*'
        $good.iqn = 'iqn.1991-05.com.microsoft:ok'; $good.targets = @('10.0.0.1; calc')
        { ConvertFrom-FsxnPlan -PlanB64 (ConvertTo-B64 $good) } | Should -Throw '*invalid target*'
    }
}

Describe 'Test-FsxnDiskSerial (G-10)' {
    It 'matches on SerialNumber (case-sensitive)' {
        Test-FsxnDiskSerial -Disk ([pscustomobject]@{ SerialNumber = ' 81Ehj+K2abcd '; UniqueId = '' }) -Serial '81Ehj+K2abcd' | Should -BeTrue
        Test-FsxnDiskSerial -Disk ([pscustomobject]@{ SerialNumber = '81ehj+k2abcd'; UniqueId = '' }) -Serial '81Ehj+K2abcd' | Should -BeFalse
    }
    It 'falls back to the NAA id in UniqueId' {
        $d = [pscustomobject]@{ SerialNumber = $null; UniqueId = '600A0980383145686A2B4B3261626365' }  # ...abce
        Test-FsxnDiskSerial -Disk $d -Serial '81Ehj+K2abcd' | Should -BeFalse
        $hex = -join ([Text.Encoding]::ASCII.GetBytes('81Ehj+K2abcd') | % { $_.ToString('X2') })
        Test-FsxnDiskSerial -Disk ([pscustomobject]@{ SerialNumber = ''; UniqueId = "600A0980$hex" }) -Serial '81Ehj+K2abcd' | Should -BeTrue
    }
}

Describe 'Get-FsxnLetterPlan (G-10)' {
    It 'is a no-op when letters already match' {
        $r = Get-FsxnLetterPlan -Current @([pscustomobject]@{ Label = 'DATA'; Letter = 'D' }) -Desired @{ DATA = 'D' }
        $r.Remove.Count | Should -Be 0
        $r.Assign.Count | Should -Be 0
    }
    It 'handles swapped letters by removing before assigning' {
        $cur = @([pscustomobject]@{ Label = 'DATA'; Letter = 'E' }, [pscustomobject]@{ Label = 'LOGS'; Letter = 'D' })
        $r = Get-FsxnLetterPlan -Current $cur -Desired @{ DATA = 'D'; LOGS = 'E' }
        ($r.Remove | Sort-Object) -join ',' | Should -Be 'D,E'
        ($r.Assign | % { "$($_.Label)=$($_.Letter)" }) -join ',' | Should -Be 'DATA=D,LOGS=E'
    }
    It 'assigns a letter to a volume that has none' {
        $r = Get-FsxnLetterPlan -Current @([pscustomobject]@{ Label = 'DATA'; Letter = '' }) -Desired @{ DATA = 'd' }
        $r.Remove.Count | Should -Be 0
        $r.Assign[0].Letter | Should -Be 'D'
    }
    It 'refuses to steal a letter from a non-FSxN volume' {
        { Get-FsxnLetterPlan -Current @([pscustomobject]@{ Label = 'DATA'; Letter = 'F' }) -Desired @{ DATA = 'D' } -UsedElsewhere @('D') } |
            Should -Throw '*non-FSxN*'
    }
    It 'fails when the label is missing or ambiguous' {
        { Get-FsxnLetterPlan -Current @() -Desired @{ DATA = 'D' } } | Should -Throw '*found 0*'
        $dup = @([pscustomobject]@{ Label = 'DATA'; Letter = 'D' }, [pscustomobject]@{ Label = 'DATA'; Letter = 'E' })
        { Get-FsxnLetterPlan -Current $dup -Desired @{ DATA = 'D' } } | Should -Throw '*found 2*'
    }
}

Describe 'ConvertFrom-FsxnPersistentTargetList (L-14)' {
    It 'parses iscsicli ListPersistentTargets output' {
        $lines = @(
            'Microsoft iSCSI Initiator Version 10.0 Build 20348', '',
            'Total of 2 peristent targets',
            '    Target Name           : iqn.1992-08.com.netapp:sn.abc:vs.4',
            '    Address and Socket    : 198.51.100.10 3260',
            '    Session Type          : Data',
            '    Initiator Name        : ROOT\ISCSIPRT\0000_0',
            '    Port Number           : <Any Port>',
            '    Target Name           : iqn.1992-08.com.netapp:sn.abc:vs.4',
            '    Address and Socket    : 198.51.100.11 3260',
            '    Initiator Name        : ROOT\ISCSIPRT\0000_0',
            '    Port Number           : 2',
            'The operation completed successfully.')
        $r = ConvertFrom-FsxnPersistentTargetList -Lines $lines
        $r.Count | Should -Be 2
        $r[0].Address | Should -Be '198.51.100.10'
        $r[0].Socket | Should -Be '3260'
        $r[0].InitiatorName | Should -Be 'ROOT\ISCSIPRT\0000_0'
        $r[0].Port | Should -Be '*'
        $r[1].Port | Should -Be '2'
    }
    It 'returns nothing when there are no persistent targets' {
        @(ConvertFrom-FsxnPersistentTargetList -Lines @('Total of 0 peristent targets', 'The operation completed successfully.')).Count | Should -Be 0
    }
}

Describe 'ConvertTo-FsxnDiskReport (status page)' {
    It 'emits serial, size and lettered partitions per disk in disk order' {
        $disks = @(
            [pscustomobject]@{ Serial = 'lWB1g+a18zBC'; Number = 2; Size = 20GB; Partitions = @(
                    [pscustomobject]@{ Letter = 'e'; Label = 'LOGS'; Size = 19GB; Free = 18GB }) },
            [pscustomobject]@{ Serial = 'lWB1g+a18zBB'; Number = 1; Size = 50GB; Partitions = @(
                    [pscustomobject]@{ Letter = $null; Label = ''; Size = 16MB; Free = 0 },
                    [pscustomobject]@{ Letter = 'D'; Label = 'DATA'; Size = 49GB; Free = 9GB }) }
        )
        $json = ConvertTo-FsxnDiskReport -Disks $disks -Now ([datetime]'2026-11-15T04:00:00Z')
        $json | Should -BeLike '{"t":"2026-11-15T04:00:00Z",*'
        $r = $json | ConvertFrom-Json
        $r.d.s | Should -Be @('lWB1g+a18zBB', 'lWB1g+a18zBC')
        $r.d[0].p.Count | Should -Be 1
        $r.d[0].p[0].l | Should -Be 'D'
        $r.d[1].p[0].l | Should -Be 'E'
        $r.d[0].p[0].f | Should -Be (9GB)
    }

    It 'keeps 22 disks under the 4 KB Standard parameter limit' {
        $disks = 0..21 | ForEach-Object {
            [pscustomobject]@{ Serial = "lWB1g+a18z$('{0:D2}' -f $_)"; Number = $_ + 1; Size = 300GB; Partitions = @(
                    [pscustomobject]@{ Letter = [char](68 + $_); Label = "SHARE$('{0:D2}' -f $_)"; Size = 299GB; Free = 100GB }) }
        }
        (ConvertTo-FsxnDiskReport -Disks $disks).Length | Should -BeLessThan 4096
    }

    It 'handles a host with no data disks' {
        (ConvertTo-FsxnDiskReport -Disks @() | ConvertFrom-Json).d.Count | Should -Be 0
    }
}

Describe 'Boot login (#153)' {
    It 'logs in only for an exact, non-empty instance-ID match' {
        Test-FsxnBootLoginAllowed -ConfigInstanceId 'i-0aaaaaaaaaaaaaaaa' -ImdsInstanceId 'i-0aaaaaaaaaaaaaaaa' | Should -BeTrue
        Test-FsxnBootLoginAllowed -ConfigInstanceId 'i-0aaaaaaaaaaaaaaaa' -ImdsInstanceId 'i-0bbbbbbbbbbbbbbbb' | Should -BeFalse
        Test-FsxnBootLoginAllowed -ConfigInstanceId 'i-0AAAAAAAAAAAAAAAA' -ImdsInstanceId 'i-0aaaaaaaaaaaaaaaa' | Should -BeFalse
        Test-FsxnBootLoginAllowed -ConfigInstanceId '' -ImdsInstanceId '' | Should -BeFalse
        Test-FsxnBootLoginAllowed -ConfigInstanceId $null -ImdsInstanceId 'i-0aaaaaaaaaaaaaaaa' | Should -BeFalse
    }
    It 'derives targets and sessions per target from the live connections' {
        $c = @('10.0.2.10', '10.0.1.10', '10.0.1.10', '10.0.2.10') | ForEach-Object { [pscustomobject]@{ TargetAddress = $_ } }
        $r = Get-FsxnBootLoginTarget -Connections $c
        $r.Targets -join ',' | Should -Be '10.0.1.10,10.0.2.10'
        $r.SessionsPerTarget | Should -Be 2
        { Get-FsxnBootLoginTarget -Connections @() } | Should -Throw '*no iSCSI connections*'
    }
    Context 'Invoke-FsxnBootLogin' {
        BeforeEach {
            Mock Write-FsxnLog {}
            Mock Start-FsxnIscsiService {}
            Mock Start-Sleep {}
            Mock Get-FsxnInitiatorIqn { 'iqn.1991-05.com.microsoft:app01' }
            Mock Connect-FsxnTarget {}
            Mock Read-FsxnBootLoginConfig { [pscustomobject]@{ instanceId = 'i-0aaaaaaaaaaaaaaaa'; targets = @('10.0.1.10'); sessionsPerTarget = 2 } }
        }
        It 'logs in without persistence on the registered instance' {
            Mock Get-FsxnImdsInstanceId { 'i-0aaaaaaaaaaaaaaaa' }
            Invoke-FsxnBootLogin | Should -Be 'logged-in'
            Should -Invoke Connect-FsxnTarget -Times 1 -Exactly -ParameterFilter { $Persistent -eq $false -and $SessionsPerTarget -eq 2 }
        }
        It 'does not log in on a copy (another instance ID)' {
            Mock Get-FsxnImdsInstanceId { 'i-0bbbbbbbbbbbbbbbb' }
            Invoke-FsxnBootLogin | Should -Be 'declined'
            Should -Invoke Connect-FsxnTarget -Times 0 -Exactly
        }
        It 'does not log in when IMDS is unavailable' {
            Mock Get-FsxnImdsInstanceId { throw 'IMDS instance-id unavailable' }
            Invoke-FsxnBootLogin | Should -Be 'no-imds'
            Should -Invoke Connect-FsxnTarget -Times 0 -Exactly
        }
        It 'does nothing without a config' {
            Mock Read-FsxnBootLoginConfig { $null }
            Mock Get-FsxnImdsInstanceId { 'i-0aaaaaaaaaaaaaaaa' }
            Invoke-FsxnBootLogin | Should -Be 'no-config'
            Should -Invoke Connect-FsxnTarget -Times 0 -Exactly
        }
        It 'retries a failed login and reports failure without throwing' {
            Mock Get-FsxnImdsInstanceId { 'i-0aaaaaaaaaaaaaaaa' }
            Mock Connect-FsxnTarget { throw 'no iSCSI sessions could be established' }
            Invoke-FsxnBootLogin -Attempts 3 -DelaySec 0 | Should -Be 'failed'
            Should -Invoke Connect-FsxnTarget -Times 3 -Exactly
        }
    }
    It 'reports the removed saved logins as a number, not with the log line' {
        # Windows-only commands do not exist in pwsh on Linux; define them so Pester can mock them.
        function global:Get-IscsiConnection { }
        function global:Get-ScheduledTask { }
        function global:iscsicli.exe { }
        Mock Get-FsxnImdsInstanceId { 'i-0aaaaaaaaaaaaaaaa' }
        Mock Get-IscsiConnection { @([pscustomobject]@{ TargetAddress = '10.0.1.10' }) }
        Mock Install-FsxnBootLogin {}
        Mock Clear-FsxnPersistentTarget { '2026-11-25T00:00:00Z [INFO] removed 4 inherited persistent iSCSI target(s)'; 4 }
        Mock ConvertFrom-FsxnPersistentTargetList { @() }
        Mock iscsicli.exe { @() }
        Mock Get-ScheduledTask { [pscustomobject]@{ TaskName = 'FsxnBootLogin' } }
        $r = Convert-FsxnSourceToBootLogin | ConvertFrom-Json
        $r.removedPersistent | Should -Be 4
        $r.persistentLeft | Should -Be 0
    }
    It 'points the startup task at the attached instance in a drill and a recovery (#166)' {
        Test-FsxnAttachNamesThisInstance -Mode 'drill' -BootLogin $true | Should -BeTrue
        Test-FsxnAttachNamesThisInstance -Mode 'recovery' -BootLogin $true | Should -BeTrue
    }
    It 'leaves the startup task alone without boot login or for another mode' {
        Test-FsxnAttachNamesThisInstance -Mode 'drill' -BootLogin $false | Should -BeFalse
        Test-FsxnAttachNamesThisInstance -Mode 'recovery' -BootLogin $false | Should -BeFalse
        Test-FsxnAttachNamesThisInstance -Mode 'noop' -BootLogin $true | Should -BeFalse
        Test-FsxnAttachNamesThisInstance -Mode '' -BootLogin $true | Should -BeFalse
    }
    It 'rejects a config with an invalid instance id or target' {
        { Write-FsxnBootLoginConfig -InstanceId 'i-x; calc' -Targets @('10.0.1.10') } | Should -Throw '*invalid instance id*'
        { Write-FsxnBootLoginConfig -InstanceId 'i-0aaaaaaaaaaaaaaaa' -Targets @('10.0.1.10; calc') } | Should -Throw '*invalid target*'
    }
}

Describe 'Wait-FsxnPostConvert (#244)' {
    BeforeEach {
        Mock Write-FsxnLog {}
        Mock Start-Sleep {}
        Mock Test-FsxnReplicationAgent { $true }
        # Windows-only cmdlet: define it so Pester can mock it on Linux.
        function global:Get-Service { }
        Mock Get-Service { [pscustomobject]@{ Status = 'Running' } }
        $script:iid = 'i-0aaaaaaaaaaaaaaaa'
    }
    It 'returns at once without the replication agent (nothing runs post-convert)' {
        Mock Test-FsxnReplicationAgent { $false }
        Mock Get-FsxnPostConvertMarker { throw 'must not be read' }
        Wait-FsxnPostConvert -InstanceId $iid | Should -Be 'no-agent'
        Should -Invoke Start-Sleep -Times 0 -Exactly
    }
    It 'returns at once when post-convert already finished on this instance (FAST launch)' {
        Mock Get-FsxnPostConvertMarker { 'i-0aaaaaaaaaaaaaaaa' }
        Wait-FsxnPostConvert -InstanceId $iid | Should -Be 'complete'
        Should -Invoke Start-Sleep -Times 0 -Exactly
    }
    It 'waits while post-convert runs and returns when it writes this instance ID (OPTIMAL launch)' {
        $script:reads = 0
        Mock Get-FsxnPostConvertMarker { $script:reads++; if ($script:reads -le 2) { $null } else { 'i-0aaaaaaaaaaaaaaaa' } }
        Wait-FsxnPostConvert -InstanceId $iid -TimeoutSec 900 -PollSec 10 | Should -Be 'complete'
        Should -Invoke Start-Sleep -Times 2 -Exactly -ParameterFilter { $Seconds -eq 10 }
    }
    It 'does not take a marker from another launch (another instance ID) as done' {
        Mock Get-FsxnPostConvertMarker { 'i-0bbbbbbbbbbbbbbbb' }
        { Wait-FsxnPostConvert -InstanceId $iid -TimeoutSec 30 -PollSec 10 } | Should -Throw '*post-convert did not finish in 30 s*'
        Should -Invoke Start-Sleep -Times 3 -Exactly
    }
    It 'fails closed when post-convert never finishes' {
        Mock Get-FsxnPostConvertMarker { $null }
        { Wait-FsxnPostConvert -InstanceId $iid -TimeoutSec 60 -PollSec 10 } | Should -Throw '*post-convert did not finish in 60 s*'
        Should -Invoke Start-Sleep -Times 6 -Exactly
    }
    Context 'Invoke-FsxnIdentity' {
        BeforeEach {
            function global:Get-IscsiConnection { }
            Mock Get-IscsiConnection { @() }
            Mock Assert-FsxnPlanTarget {}
            Mock Get-FsxnInitiatorIqn { 'iqn.1991-05.com.microsoft:drill-0a' }
            $script:plan = @{ schema = 2; mode = 'drill'; instanceId = 'i-0aaaaaaaaaaaaaaaa'
                iqn = 'iqn.1991-05.com.microsoft:drill-0a'; targets = @('10.0.1.10'); disks = @(@{ serial = 'abc' }) }
        }
        It 'waits for post-convert before any iSCSI work' {
            Mock Wait-FsxnPostConvert { throw 'post-convert did not finish in 900 s' }
            { Invoke-FsxnIdentity -PlanB64 (ConvertTo-B64 $plan) } | Should -Throw '*post-convert did not finish*'
            Should -Invoke Wait-FsxnPostConvert -Times 1 -Exactly -ParameterFilter { $InstanceId -eq 'i-0aaaaaaaaaaaaaaaa' }
            Should -Invoke Get-IscsiConnection -Times 0 -Exactly
            Should -Invoke Get-FsxnInitiatorIqn -Times 0 -Exactly
        }
        It 'passes the wait''s log lines to the step output, without its status word (#266)' {
            Mock Wait-FsxnPostConvert { '2026-12-11T01:10:45Z [INFO] post-convert: complete on i-0aaaaaaaaaaaaaaaa (waited 0 s)'; 'complete' }
            Mock Get-IscsiConnection { throw 'stop here' }
            $script:lines = @()
            try { Invoke-FsxnIdentity -PlanB64 (ConvertTo-B64 $plan) | ForEach-Object { $script:lines += $_ } } catch { }
            ($script:lines -join "`n") | Should -BeLike '*post-convert: complete on i-0aaaaaaaaaaaaaaaa (waited 0 s)*'
            $script:lines | Should -Not -Contain 'complete'
        }
        It 'takes the bound from the plan, 900 s when the plan has none' {
            Mock Wait-FsxnPostConvert { throw 'stop here' }
            { Invoke-FsxnIdentity -PlanB64 (ConvertTo-B64 $plan) } | Should -Throw 'stop here'
            Should -Invoke Wait-FsxnPostConvert -Times 1 -Exactly -ParameterFilter { $TimeoutSec -eq 900 }
            $plan.postConvertWaitSeconds = 300
            { Invoke-FsxnIdentity -PlanB64 (ConvertTo-B64 $plan) } | Should -Throw 'stop here'
            Should -Invoke Wait-FsxnPostConvert -Times 1 -Exactly -ParameterFilter { $TimeoutSec -eq 300 }
        }
    }
}
