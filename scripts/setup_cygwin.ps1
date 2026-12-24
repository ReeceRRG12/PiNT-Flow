# Build tools only. The application installer never runs Cygwin setup.
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Use a disposable GitHub runner for setup' }
$setup = Join-Path $env:RUNNER_TEMP 'setup-x86_64.exe'
$root = Join-Path $env:RUNNER_TEMP 'cygwin64'
$cache = Join-Path $env:RUNNER_TEMP 'cygwin-cache'
curl.exe --fail --location --proto '=https' --retry 3 --max-time 90 --output $setup https://cygwin.com/setup/setup-2.941.x86_64.exe
if ($LASTEXITCODE -ne 0 -or (Get-FileHash $setup).Hash -ne '9d31ffc08b14eaaf5ddf15799a934f6bc1be3d87ed986736cb1980c508ed9502') {
    throw 'Unexpected Cygwin setup download'
}
# Keep signature and package verification enabled.
$install = Start-Process $setup -PassThru -Wait -ArgumentList @(
    '-q','-B','-n','-N','-d','-R',$root,'-l',$cache,
    '-s','https://mirrors.dotsrc.org/cygwin/','-O',
    '-P','gcc-core,cygwin-devel,make,binutils,tar,gzip'
)
if ($install.ExitCode -ne 0 -or !(Test-Path "$root\bin\gcc.exe")) {
    Get-Content "$root\var\log\setup.log" -Tail 30 -ErrorAction SilentlyContinue
    throw "Cygwin toolchain setup failed: $($install.ExitCode)"
}
"CYGWIN_ROOT=$root" >> $env:GITHUB_ENV
