<#
.SYNOPSIS
Installs the read-only monitoring agent. Run in PowerShell as an administrator.
.EXAMPLE
.\install.ps1 -Server https://lab.example.com
Asks for the enrollment token, or reads AUTOPILOT_ENROLLMENT_TOKEN.
#>
param(
    [Parameter(Mandatory)] [string] $Server,
    # Python 3.12.4 or later, installed for all users.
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
if (-not (Test-Path $Python)) { throw "Python was not found at $Python. Use -Python to give its path." }
if ($Python.StartsWith("$env:SystemDrive\Users\", 'OrdinalIgnoreCase')) {
    throw 'Install Python for all users. The agent account cannot open personal folders.'
}
Invoke-Checked $Python @('-c', 'import sys; sys.exit(sys.version_info < (3, 12, 4))')

$program = "$env:ProgramFiles\AILabAutopilot"
$data = "$env:ProgramData\AILabAutopilot"
$task = 'AI Lab Autopilot agent'
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue

# Anyone can create folders in ProgramData, and an owner can always change access.
# So a folder prepared by someone else is refused.
if (Test-Path $data) {
    $owner = (Get-Acl $data).GetOwner([Security.Principal.SecurityIdentifier]).Value
    if ($owner -notin 'S-1-5-32-544', 'S-1-5-18') {
        throw "$data was not created by this installer. Check it, delete it, then run this again."
    }
} else {
    New-Item -ItemType Directory $data | Out-Null
    Invoke-Checked "$env:SystemRoot\System32\icacls.exe" @($data, '/setowner', '*S-1-5-32-544', '/Q')
}
# Only SYSTEM, administrators and the agent's account may open the data folder.
Invoke-Checked "$env:SystemRoot\System32\icacls.exe" @(
    $data, '/inheritance:r', '/grant:r',
    '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-19:(OI)(CI)M', '/Q')

Invoke-Checked $Python @('-m', 'venv', '--clear', $program)
$pip = @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check')
Invoke-Checked "$program\Scripts\python.exe" ($pip + @('--require-hashes', '-r', "$PSScriptRoot\requirements.txt"))
$wheels = (Get-ChildItem "$PSScriptRoot\*.whl").FullName
Invoke-Checked "$program\Scripts\python.exe" ($pip + @('--no-deps', '--no-index') + $wheels)

if (-not (Test-Path "$data\identity.json")) {
    Invoke-Checked "$program\Scripts\autopilot-agent.exe" @('enroll', '--server', $Server)
}

# LocalService is a built-in account with very few rights.
$action = New-ScheduledTaskAction -Execute "$program\Scripts\autopilot-agent.exe" -Argument 'run --log-file'
$trigger = New-ScheduledTaskTrigger -AtStartup
$account = New-ScheduledTaskPrincipal -UserId 'S-1-5-19' -LogonType ServiceAccount -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $account `
    -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task
Write-Output "The agent is running. Its log is $data\agent.log"
