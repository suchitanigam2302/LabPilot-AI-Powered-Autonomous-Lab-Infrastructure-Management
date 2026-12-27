<#
.SYNOPSIS
Installs the optional maintenance executor. Run in PowerShell as an administrator.
.DESCRIPTION
Install the monitoring agent first. Without this program, nothing can change the computer.
.EXAMPLE
.\install.ps1 -DispatcherKey <public key>
.EXAMPLE
.\install.ps1 -DispatcherKey <public key> -AllowRestart
#>
param(
    [Parameter(Mandatory)] [string] $DispatcherKey,
    # Also accept signed commands to restart this computer.
    [switch] $AllowRestart,
    [string] $Python = "$env:ProgramFiles\Python312\python.exe"
)
$ErrorActionPreference = 'Stop'

function Invoke-Checked([string] $Program, [string[]] $Arguments) {
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed with exit code $LASTEXITCODE." }
}

$identity = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run this in PowerShell as an administrator.'
}
$agentData = "$env:ProgramFiles\AILabAutopilot\data"
if (-not (Test-Path "$agentData\identity.json")) { throw 'Install and enroll the monitoring agent first.' }
if (-not (Test-Path $Python)) { throw "Python was not found at $Python. Use -Python to give its path." }
if ($Python.StartsWith("$env:SystemDrive\Users\", 'OrdinalIgnoreCase')) {
    throw 'Install Python for all users. A personal copy could be changed by its owner.'
}

# Program Files, because ordinary users cannot create anything there.
$root = "$env:ProgramFiles\AILabAutopilotExecutor"
$task = 'AI Lab Autopilot executor'
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
foreach ($folder in $root, "$root\state", "$root\exchange", "$root\exchange\inbox", "$root\exchange\outbox") {
    New-Item -ItemType Directory -Force $folder | Out-Null
}
$icacls = "$env:SystemRoot\System32\icacls.exe"
$full = @('*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F')
Invoke-Checked $icacls (@("$root\state", '/inheritance:r', '/grant:r') + $full + '/Q')
# The agent's account may add commands and read results. Nobody else may enter.
Invoke-Checked $icacls (@("$root\exchange\inbox", '/inheritance:r', '/grant:r') + $full + @('*S-1-5-19:(OI)(CI)M', '/Q'))
Invoke-Checked $icacls (@("$root\exchange\outbox", '/inheritance:r', '/grant:r') + $full + @('*S-1-5-19:(OI)(CI)RX', '/Q'))

$program = "$root\app"
Invoke-Checked $Python @('-m', 'venv', '--clear', $program)
$pip = @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check')
Invoke-Checked "$program\Scripts\python.exe" ($pip + @('--require-hashes', '-r', "$PSScriptRoot\requirements.txt"))
$wheels = (Get-ChildItem "$PSScriptRoot\*.whl").FullName
Invoke-Checked "$program\Scripts\python.exe" ($pip + @('--no-deps', '--no-index') + $wheels)

$setup = @('setup', '--agent-data', $agentData, '--dispatcher-key', $DispatcherKey)
if ($AllowRestart) { $setup += @('--allow', 'restart_computer') }
Invoke-Checked "$program\Scripts\autopilot-executor.exe" $setup

$action = New-ScheduledTaskAction -Execute "$program\Scripts\autopilot-executor.exe" -Argument 'run --log-file'
$trigger = New-ScheduledTaskTrigger -AtStartup
$account = New-ScheduledTaskPrincipal -UserId 'S-1-5-18' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $account `
    -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task
Write-Output "Maintenance is possible. The log is $root\state\executor.log"
