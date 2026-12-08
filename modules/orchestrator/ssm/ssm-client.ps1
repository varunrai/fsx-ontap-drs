# #163: the trigger starts and watches the AttachLuns Automation through the two AWS SDK assemblies that ship inside the
# AWSPowerShell module, without importing the module. The import loads 443 assemblies and a 73 MB format file and
# took 44 to 47 s on a t3.large; this path took about 2 s (#162). It only defines functions: nothing runs until the
# trigger calls them. If the SDK cannot be loaded, it falls back to Import-Module AWSPowerShell and the cmdlets.
$script:FsxnSsmClient = $null

function Test-FsxnSdkLoadError([System.Exception]$Exception) {
    # True when an exception (or one it wraps) is an assembly load failure, which happens before any request is sent.
    for ($e = $Exception; $e; $e = $e.InnerException) {
        if ($e -is [System.IO.FileNotFoundException] -or $e -is [System.IO.FileLoadException] -or
            $e -is [System.TypeLoadException] -or $e -is [System.BadImageFormatException]) { return $true }
    }
    return $false
}

function Get-FsxnAwsPowerShellBase {
    # Highest installed AWSPowerShell version folder, or $null.
    $root = Join-Path ([string]$env:ProgramFiles) 'WindowsPowerShell\Modules\AWSPowerShell'
    if (-not (Test-Path -LiteralPath $root)) { return $null }
    $dir = Get-ChildItem -LiteralPath $root -Directory | Where-Object { $_.Name -as [version] } |
        Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
    if ($dir) { return $dir.FullName }
    return $null
}

function Use-FsxnSsmModule {
    Import-Module AWSPowerShell -ErrorAction Stop
    $script:FsxnSsmClient = 'module'
    return 'module'
}

function Get-FsxnSsmClient([string]$Region) {
    # An AmazonSimpleSystemsManagementClient, or 'module' when the cmdlets are used instead.
    if ($script:FsxnSsmClient) { return $script:FsxnSsmClient }
    try {
        $base = Get-FsxnAwsPowerShellBase
        if (-not $base) { throw 'AWSPowerShell module folder not found' }
        foreach ($f in 'AWSSDK.Core.dll', 'AWSSDK.SimpleSystemsManagement.dll') {
            if (-not (Test-Path -LiteralPath (Join-Path $base $f))) { throw "$f not found in $base" }
        }
        # The SSM SDK references an older System.Text.Json than the module ships; AWSPowerShell redirects it with its
        # own resolver, so this one loads any missing dependency by simple name from the same folder. It is C#,
        # because the resolve event can fire on a thread with no PowerShell runspace.
        if (-not ('FsxnDrSdkResolver' -as [type])) {
            Add-Type -TypeDefinition 'public static class FsxnDrSdkResolver { static string dir; public static void Register(string d) { if (dir != null) { return; } dir = d; System.AppDomain.CurrentDomain.AssemblyResolve += (s, e) => { var p = System.IO.Path.Combine(dir, new System.Reflection.AssemblyName(e.Name).Name + ".dll"); return System.IO.File.Exists(p) ? System.Reflection.Assembly.LoadFrom(p) : null; }; } }'
        }
        [FsxnDrSdkResolver]::Register($base)
        [void][System.Reflection.Assembly]::LoadFrom((Join-Path $base 'AWSSDK.Core.dll'))
        [void][System.Reflection.Assembly]::LoadFrom((Join-Path $base 'AWSSDK.SimpleSystemsManagement.dll'))
        $script:FsxnSsmClient = New-Object Amazon.SimpleSystemsManagement.AmazonSimpleSystemsManagementClient ([Amazon.RegionEndpoint]::GetBySystemName($Region))
        return $script:FsxnSsmClient
    } catch {
        Write-Host "trigger: AWS SDK not loaded ($($_.Exception.Message)); importing AWSPowerShell"
        return (Use-FsxnSsmModule)
    }
}

function Start-FsxnAutomation([string]$DocumentName, [string]$InstanceId, [string]$Region, [string]$ClientToken = '') {
    # Starts the Automation with one InstanceId parameter; returns the execution ID. #200: with a ClientToken a second
    # start (same token and parameters) returns the first execution instead of starting another (lab run 9: the
    # execution ID is the token; a repeat after the execution finished also returns it).
    $c = Get-FsxnSsmClient $Region
    if ($c -ne 'module') {
        try {
            $r = New-Object Amazon.SimpleSystemsManagement.Model.StartAutomationExecutionRequest
            $r.DocumentName = $DocumentName
            $p = New-Object 'System.Collections.Generic.Dictionary[string, System.Collections.Generic.List[string]]'
            $v = New-Object 'System.Collections.Generic.List[string]'
            $v.Add($InstanceId)
            $p['InstanceId'] = $v
            $r.Parameters = $p
            if ($ClientToken) { $r.ClientToken = $ClientToken }
            return [string]$c.StartAutomationExecutionAsync($r).GetAwaiter().GetResult().AutomationExecutionId
        } catch {
            # Only a load failure falls back (no request was sent); an API error is rethrown so nothing starts twice.
            if (-not (Test-FsxnSdkLoadError $_.Exception)) { throw }
            Write-Host "trigger: AWS SDK call failed to load ($($_.Exception.Message)); importing AWSPowerShell"
            $c = Use-FsxnSsmModule
        }
    }
    # L-12: -Parameter takes a plain string, not an array.
    if ($ClientToken) { return [string](Start-SSMAutomationExecution -DocumentName $DocumentName -Parameter @{ InstanceId = [string]$InstanceId } -ClientToken $ClientToken -Region $Region) }
    return [string](Start-SSMAutomationExecution -DocumentName $DocumentName -Parameter @{ InstanceId = [string]$InstanceId } -Region $Region)
}

function Get-FsxnAutomation([string]$ExecutionId, [string]$Region) {
    # Returns @{ Status; FailureMessage } for an Automation execution.
    $c = Get-FsxnSsmClient $Region
    if ($c -ne 'module') {
        try {
            $r = New-Object Amazon.SimpleSystemsManagement.Model.GetAutomationExecutionRequest
            $r.AutomationExecutionId = $ExecutionId
            $e = $c.GetAutomationExecutionAsync($r).GetAwaiter().GetResult().AutomationExecution
            return [pscustomobject]@{ Status = [string]$e.AutomationExecutionStatus; FailureMessage = [string]$e.FailureMessage }
        } catch {
            if (-not (Test-FsxnSdkLoadError $_.Exception)) { throw }
            Write-Host "trigger: AWS SDK call failed to load ($($_.Exception.Message)); importing AWSPowerShell"
            $c = Use-FsxnSsmModule
        }
    }
    $e = Get-SSMAutomationExecution -AutomationExecutionId $ExecutionId -Region $Region
    return [pscustomobject]@{ Status = [string]$e.AutomationExecutionStatus; FailureMessage = [string]$e.FailureMessage }
}
