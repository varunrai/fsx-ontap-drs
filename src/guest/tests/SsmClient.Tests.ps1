# #163: the trigger's SSM client (modules/orchestrator/ssm/ssm-client.ps1). The AWS SDK path itself needs the Windows
# AWSPowerShell module and was measured live (#162); these tests cover the decisions around it and the module fallback.
BeforeAll {
    . (Join-Path $PSScriptRoot '..' '..' '..' 'modules' 'orchestrator' 'ssm' 'ssm-client.ps1')
    function global:Start-SSMAutomationExecution { param($DocumentName, $Parameter, $Region) }
    function global:Get-SSMAutomationExecution { param($AutomationExecutionId, $Region) }
}

AfterAll {
    Remove-Item function:global:Start-SSMAutomationExecution, function:global:Get-SSMAutomationExecution -ErrorAction SilentlyContinue
}

Describe 'Test-FsxnSdkLoadError' {
    It 'is true for assembly load failures, also when wrapped' {
        Test-FsxnSdkLoadError ([System.IO.FileNotFoundException]::new('System.Text.Json')) | Should -BeTrue
        Test-FsxnSdkLoadError ([System.IO.FileLoadException]::new('x')) | Should -BeTrue
        Test-FsxnSdkLoadError ([System.TypeLoadException]::new('x')) | Should -BeTrue
        $wrapped = [System.Management.Automation.MethodInvocationException]::new('GetResult', [System.IO.FileNotFoundException]::new('x'))
        Test-FsxnSdkLoadError $wrapped | Should -BeTrue
    }
    It 'is false for API and other errors, so a sent request is never repeated' {
        Test-FsxnSdkLoadError ([System.InvalidOperationException]::new('AccessDenied')) | Should -BeFalse
        Test-FsxnSdkLoadError ([System.Exception]::new('x', [System.Net.WebException]::new('timeout'))) | Should -BeFalse
        Test-FsxnSdkLoadError $null | Should -BeFalse
    }
}

Describe 'Get-FsxnSsmClient' {
    BeforeEach { $script:FsxnSsmClient = $null }
    It 'falls back to the AWSPowerShell module when its folder is missing' {
        Mock Get-FsxnAwsPowerShellBase { $null }
        Mock Import-Module { }
        Get-FsxnSsmClient 'ap-southeast-1' 6>$null | Should -Be 'module'
        Should -Invoke Import-Module -Times 1 -ParameterFilter { $Name -eq 'AWSPowerShell' }
    }
    It 'falls back when the SDK assemblies are not in the module folder' {
        $dir = Join-Path $TestDrive 'AWSPowerShell' '5.0.327'
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
        Mock Get-FsxnAwsPowerShellBase { $dir }
        Mock Import-Module { }
        Get-FsxnSsmClient 'ap-southeast-1' 6>$null | Should -Be 'module'
    }
    It 'fails when neither the SDK nor the module can be loaded' {
        Mock Get-FsxnAwsPowerShellBase { $null }
        Mock Import-Module { throw 'module not found' }
        { Get-FsxnSsmClient 'ap-southeast-1' 6>$null } | Should -Throw '*module not found*'
    }
    It 'reuses the first client' {
        $script:FsxnSsmClient = 'module'
        Mock Get-FsxnAwsPowerShellBase { throw 'should not be called' }
        Get-FsxnSsmClient 'ap-southeast-1' | Should -Be 'module'
    }
}

Describe 'Get-FsxnAwsPowerShellBase' {
    It 'picks the highest version folder' {
        $root = Join-Path $TestDrive 'pf'
        foreach ($v in '4.1.9', '5.0.327', '5.0.40', 'notes') { New-Item -ItemType Directory -Path (Join-Path $root 'WindowsPowerShell' 'Modules' 'AWSPowerShell' $v) -Force | Out-Null }
        $old = $env:ProgramFiles
        try {
            $env:ProgramFiles = $root
            Split-Path -Leaf (Get-FsxnAwsPowerShellBase) | Should -Be '5.0.327'
        } finally { $env:ProgramFiles = $old }
    }
}

Describe 'Start-FsxnAutomation and Get-FsxnAutomation with the module' {
    BeforeEach { $script:FsxnSsmClient = 'module' }
    It 'passes the instance ID as a plain string (L-12) and returns the execution ID' {
        Mock Start-SSMAutomationExecution { 'exec-1' }
        Start-FsxnAutomation -DocumentName 'drs-fsxn-AttachLuns' -InstanceId 'i-0bbbbbbbbbbbbbbbb' -Region 'ap-southeast-1' | Should -Be 'exec-1'
        Should -Invoke Start-SSMAutomationExecution -Times 1 -ParameterFilter {
            $DocumentName -eq 'drs-fsxn-AttachLuns' -and $Region -eq 'ap-southeast-1' -and $Parameter.InstanceId -is [string] -and $Parameter.InstanceId -eq 'i-0bbbbbbbbbbbbbbbb'
        }
    }
    It 'returns status and failure message' {
        Mock Get-SSMAutomationExecution { [pscustomobject]@{ AutomationExecutionStatus = 'Failed'; FailureMessage = 'Step fails' } }
        $e = Get-FsxnAutomation -ExecutionId 'exec-1' -Region 'ap-southeast-1'
        $e.Status | Should -Be 'Failed'
        $e.FailureMessage | Should -Be 'Step fails'
    }
}
