# Run in an isolated Windows x64 build environment with Inno Setup 6.
[CmdletBinding()]
param([switch]$SmokeTest, [switch]$TestExisting)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
if (!$TestExisting) {
    $compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
    if (-not (Test-Path -LiteralPath $compiler)) {
        $compiler = (Get-Command ISCC.exe -ErrorAction Stop).Source
    }
    python scripts/build_desktop.py
    if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
    & $compiler /Qp packaging\windows.iss
    if ($LASTEXITCODE -ne 0) { throw 'Installer build failed' }
} elseif (!$SmokeTest) {
    throw 'Use -TestExisting with -SmokeTest to check an already built installer'
}
$version = python -c 'from flow.brand import VERSION; print(VERSION)'
if ($LASTEXITCODE -ne 0) { throw 'Version lookup failed' }
$setup = (Resolve-Path "dist\PiNT-Flow-$version-Windows-x64.exe").Path
Get-FileHash -Algorithm SHA256 $setup
if (-not $SmokeTest) { return }
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or
    $env:PINT_FLOW_OFFLINE -or (Test-Path -LiteralPath '.local/offline-only')) {
    throw 'Use a GitHub-hosted Windows runner for this installation test'
}
# Exercise the installed Python package independently of the bundled iPerf3 binary.
python -I -B scripts/check_native_hosted.py
if ($LASTEXITCODE -ne 0) { throw 'Native TCP loopback checks failed' }
$testRoot = Join-Path $env:RUNNER_TEMP ([guid]::NewGuid().ToString())
$install = Join-Path $testRoot 'PiNT Flow'
$env:FLOW_HOME = Join-Path $testRoot 'State'
Write-Output "Testing the installer on $([Environment]::OSVersion.VersionString)"
$env:QT_QPA_PLATFORM = 'windows'
$job = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',('/DIR="{0}"' -f $install)) -PassThru -Wait
if ($job.ExitCode -ne 0) { throw "Setup failed with code $($job.ExitCode)" }
$binary = Join-Path $install 'PiNT Flow.exe'
if ($TestExisting) {
    # A second 0.4 install must replace the existing payload even at the same version.
    $expected = (Get-FileHash -LiteralPath $binary).Hash
    [System.IO.File]::AppendAllText($binary, 'reinstall-test')
    $job = Start-Process -FilePath $setup -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',('/DIR="{0}"' -f $install)) -PassThru -Wait
    if ($job.ExitCode -ne 0 -or (Get-FileHash -LiteralPath $binary).Hash -ne $expected) {
        throw 'Same-version reinstall did not restore the application'
    }
    Write-Output 'Confirmed same-version installer replacement in the temporary test directory.'
}
$pe = [System.IO.File]::ReadAllBytes($binary)
$header = [BitConverter]::ToInt32($pe, 60)
if ([BitConverter]::ToUInt16($pe, $header + 4) -ne 0x8664) { throw 'Expected an AMD64 payload' }
$engine = Join-Path $install '_internal\engine'
foreach ($name in 'iperf3.exe','cygwin1.dll','IPERF3-LICENSE.txt','CYGWIN_LICENSE','COPYING','COPYING.LIB','COPYING.NEWLIB') {
    if (!(Test-Path -LiteralPath (Join-Path $engine $name) -PathType Leaf)) { throw "Missing $name" }
}
foreach ($name in 'GPL-3.0','LGPL-3.0','Python','VERSIONS') {
    $text = Join-Path $install "_internal\licences\$name.txt"
    if (!(Test-Path -LiteralPath $text) -or (Get-Item $text).Length -eq 0) { throw "Missing $name.txt" }
}
Get-Content (Join-Path $install '_internal\licences\VERSIONS.txt')
if ((Get-FileHash (Join-Path $engine 'cygwin1.dll')).Hash -ne 'ed9d5379061e5de79c3375cc62246c2142ea1c97d94f4d16bfbea6fb1b7fc889') {
    throw 'Installed Cygwin DLL does not match the published runtime source'
}
python scripts/check_bundled_engine.py (Join-Path $engine 'iperf3.exe')
if ($LASTEXITCODE -ne 0) { throw 'Bundled iPerf3 transfer checks failed' }
$env:QT_ACCESSIBILITY = '1'
$process = Start-Process -FilePath $binary -WorkingDirectory $testRoot -PassThru
try {
    Start-Sleep -Seconds 8
    $process.Refresh()
    if ($process.HasExited) { throw "App exited during startup with code $($process.ExitCode)" }
    if ('qwindows.dll' -notin $process.Modules.ModuleName) { throw 'Qt Windows platform did not load' }
    $archive = Join-Path $env:FLOW_HOME 'measurements.sqlite3'
    if (!(Test-Path -LiteralPath $archive) -or (Get-Item $archive).Length -eq 0) { throw 'History did not initialise' }
    if (Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object OwningProcess -EQ $process.Id) { throw 'Unexpected listener' }
    python -I -B scripts/check_windows_stop.py $process.Id $binary
    if ($LASTEXITCODE -ne 0) { throw 'Installed desktop Stop check failed' }
} finally {
    if (-not $process.HasExited) { Stop-Process -Id $process.Id -Force; $process.WaitForExit(5000) }
}
$uninstall = Join-Path $install 'unins000.exe'
$job = Start-Process -FilePath $uninstall -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART') -PassThru -Wait
if ($job.ExitCode -ne 0 -or (Test-Path -LiteralPath $binary) -or (Test-Path -LiteralPath $engine)) { throw 'Removal failed' }
Write-Output 'Verified x64 application, installer, native Windows startup, history and removal.'
