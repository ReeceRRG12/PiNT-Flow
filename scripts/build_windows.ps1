# Run in an isolated Windows x64 build environment with Inno Setup 6.
[CmdletBinding()]
param([switch]$SmokeTest)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
if (-not (Test-Path -LiteralPath $compiler)) {
    $compiler = (Get-Command ISCC.exe -ErrorAction Stop).Source
}
python scripts/build_desktop.py
if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
& $compiler /Qp packaging\windows.iss
if ($LASTEXITCODE -ne 0) { throw 'Installer build failed' }
$setup = (Resolve-Path 'dist\PiNT-Flow-0.1.0-beta.4-Windows-x64.exe').Path
Get-FileHash -Algorithm SHA256 $setup
if (-not $SmokeTest) { return }
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Use a disposable runner for this installation test' }
$testRoot = Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString())
$install = Join-Path $testRoot 'App'
$env:FLOW_HOME = Join-Path $testRoot 'State'
$env:QT_QPA_PLATFORM = 'offscreen'
$job = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',('/DIR="{0}"' -f $install)) -PassThru -Wait
if ($job.ExitCode -ne 0) { throw "Setup failed with code $($job.ExitCode)" }
$binary = Join-Path $install 'PiNT Flow.exe'
$pe = [System.IO.File]::ReadAllBytes($binary)
$header = [BitConverter]::ToInt32($pe, 60)
if ([BitConverter]::ToUInt16($pe, $header + 4) -ne 0x8664) { throw 'Expected an AMD64 payload' }
if (Get-ChildItem -Path $install -Filter iperf3.exe -File -Recurse) { throw 'Unexpected engine in installer' }
$process = Start-Process -FilePath $binary -WorkingDirectory $testRoot -PassThru
try {
    Start-Sleep -Seconds 8
    $process.Refresh()
    if ($process.HasExited) { throw "App exited during startup with code $($process.ExitCode)" }
    if (Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object OwningProcess -EQ $process.Id) { throw 'Unexpected listener' }
} finally {
    if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force; $process.WaitForExit(5000) }
}
$uninstall = Join-Path $install 'unins000.exe'
$job = Start-Process -FilePath $uninstall -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART') -PassThru -Wait
if ($job.ExitCode -ne 0 -or (Test-Path -LiteralPath $binary)) { throw 'Removal failed' }
Write-Output 'Verified x64 application, installer, offscreen startup and removal.'
