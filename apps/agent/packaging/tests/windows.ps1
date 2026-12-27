<#
Installs, upgrades and removes the agent. Changes this computer, so use it only on a
disposable one, in PowerShell as an administrator: .\windows.ps1 OLD.msi NEW.msi PYTHON
PYTHON runs the stand-in server.
#>
param([string] $Old, [string] $New, [string] $Python = 'python')
$ErrorActionPreference = 'Stop'
$Old, $New = (Resolve-Path $Old).Path, (Resolve-Path $New).Path
$root = "$env:ProgramFiles\AILabAutopilot"
$data = "$root\data"
$name = 'AILabAutopilotAgent'
$token = 'ale_for-the-installer-test'
$seen = New-TemporaryFile
$logs = New-Item -ItemType Directory "$env:TEMP\agent-test-$(Get-Random)"

function Confirm-That([string] $What, [scriptblock] $Test, [int] $Seconds = 0) {
    $end = (Get-Date).AddSeconds($Seconds)
    while ($true) {
        $good = try { & $Test } catch { $false }
        if ($good) { Write-Output "ok: $What"; return }
        if ((Get-Date) -ge $end) { break }
        Start-Sleep 1
    }
    Get-Content "$data\agent.log" -Tail 30 -ErrorAction SilentlyContinue | Write-Host
    if ($env:GITHUB_ACTIONS) {
        # Shown on the run's page, because the log needs a sign-in.
        $left = @(Get-ChildItem $root -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 3 -ExpandProperty Name) -join ', '
        $last = @(Get-Content $seen -Tail 3 -ErrorAction SilentlyContinue) -join ', '
        Write-Host "::error::FAILED: $What. Installer: $code. Service: $((Get-Agent).State). Last requests: $last. Files: $left"
    }
    throw "FAILED: $What"
}
function Invoke-Installer([string] $Name, [string[]] $Arguments) {
    # Everything is logged, to see whether the token leaks.
    $process = Start-Process msiexec -ArgumentList ($Arguments + '/qn', '/norestart', '/l*v', "$logs\$Name.log") -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        Select-String -Path "$logs\$Name.log" -Pattern 'Return value 3', 'Error \d+' -Context 12, 2 | Select-Object -First 4 | Out-String | Write-Host
    }
    $process.ExitCode
}
function Get-Agent { Get-CimInstance Win32_Service -Filter "Name='$name'" }

$code = Invoke-Installer 'wrong' @('/i', "`"$Old`"", 'SERVER=http://lab.example.com', "TOKEN=$token")
Confirm-That 'a wrong address stops the installation' { $code -eq 1603 -and -not (Get-Agent) -and -not (Test-Path $root) }

# The server is still off, as when the network is not ready.
$code = Invoke-Installer 'install' @('/i', "`"$Old`"", 'SERVER=http://127.0.0.1:9180', "TOKEN=$token")
Confirm-That 'silent installation' { $code -eq 0 }
Confirm-That 'runs, and starts with Windows' { (Get-Agent).State -eq 'Running' -and (Get-Agent).StartMode -eq 'Auto' }
Confirm-That 'account without rights' { (Get-Agent).StartName -eq 'NT AUTHORITY\LocalService' }
Confirm-That 'restarts after a crash' { (sc.exe qfailure $name | Out-String) -match 'RESTART' }
Confirm-That 'only SYSTEM, administrators and the agent may open the data' {
    $sids = (Get-Acl $data).Access | ForEach-Object { $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value }
    (($sids | Sort-Object -Unique) -join ',') -eq 'S-1-5-18,S-1-5-19,S-1-5-32-544'
}
Confirm-That 'the agent cannot change its program' {
    # Only Users (read) and the usual owners. LocalService has no entry of its own.
    -not ((Get-Acl "$root\python\python.exe").Access | Where-Object {
        $_.IdentityReference -match 'LOCAL SERVICE|\\Users$' -and $_.FileSystemRights -match 'Write|Modify|FullControl' })
}

$server = Start-Process $Python -ArgumentList "`"$PSScriptRoot\fake_server.py`"", "`"$seen`"" -PassThru -NoNewWindow
try {
    Confirm-That 'joins once the server answers' { Test-Path "$data\identity.json" } 90
    Confirm-That 'the token is deleted' { -not (Test-Path "$data\setup.json") } 10
    Confirm-That 'readings arrive' { (Get-Content $seen) -contains 'metrics' } 130
    Confirm-That 'no token in any log' { -not (Select-String -Path "$logs\*.log", "$data\agent.log" -SimpleMatch $token) }

    $process = Get-Process -Id (Get-Agent).ProcessId
    Write-Output "note: $([int]($process.WorkingSet64 / 1MB)) MB of memory"
    Stop-Process -Id $process.Id -Force
    Confirm-That 'comes back after a crash' { (Get-Agent).State -eq 'Running' } 90

    $before = Get-Content "$data\identity.json" -Raw
    # Deployment tools give the same values each time.
    $code = Invoke-Installer 'upgrade' @('/i', "`"$New`"", 'SERVER=http://127.0.0.1:9180', "TOKEN=$token")
    Confirm-That 'silent upgrade' { $code -eq 0 -and (Get-Agent).State -eq 'Running' }
    Confirm-That 'only the new version is installed' {
        $found = @(Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*' | Where-Object { $_.PSObject.Properties['DisplayName'] -and $_.DisplayName -eq 'AI Lab Autopilot agent' })
        $found.Count -eq 1 -and $found[0].DisplayVersion -eq '0.1.1'
    }
    Confirm-That 'still the same computer' { (Get-Content "$data\identity.json" -Raw) -eq $before }
    Confirm-That 'joined only once' { @(Get-Content $seen | Where-Object { $_ -eq 'enroll' }).Count -eq 1 }
    Confirm-That 'reports again' { (Get-Content $seen | Select-Object -Last 1) -in 'heartbeat', 'metrics' } 30

    $code = Invoke-Installer 'remove' @('/x', "`"$New`"")
    Confirm-That 'silent removal' { $code -eq 0 -and -not (Get-Agent) }
    Confirm-That 'the server was told' { (Get-Content $seen | Select-Object -Last 1) -eq 'goodbye' }
    Confirm-That 'nothing is left' { -not (Test-Path $root) }
} finally {
    Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
}
Write-Output 'All checks passed.'
