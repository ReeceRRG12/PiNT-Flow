# UI Automation is scoped to the temporary installation launched by build_windows.ps1.
param([Parameter(Mandatory)][int]$AppId)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or
    $env:PINT_FLOW_OFFLINE -or (Test-Path -LiteralPath "$PSScriptRoot\..\.local\offline-only")) {
    throw 'Only for the GitHub-hosted Windows installer check'
}
$app = Get-Process -Id $AppId
$root = Split-Path -Parent $env:FLOW_HOME
if ((Split-Path -Parent $root) -ne $env:RUNNER_TEMP -or
    $app.Path -ne (Join-Path $root 'PiNT Flow\PiNT Flow.exe')) {
    throw 'Unexpected application or state directory'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$window = [System.Windows.Automation.AutomationElement]::FromHandle($app.MainWindowHandle)
if ($window.Current.ProcessId -ne $AppId) { throw 'Wrong window' }

function Find-FlowControl([string]$Name, $Pattern) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        foreach ($item in $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)) {
            if (!$item.Current.IsEnabled -or $item.Current.ProcessId -ne $AppId) { continue }
            if ($Name -eq 'Advanced' -and $item.Current.IsOffscreen) { continue }
            if (!$Pattern) { return $item }
            $action = $null
            if ($item.TryGetCurrentPattern($Pattern, [ref]$action)) { return $action }
        }
        Start-Sleep -Milliseconds 50
    } while ($timer.Elapsed.TotalSeconds -lt 6)
    throw "Missing Flow control $Name"
}

$invoke = [System.Windows.Automation.InvokePattern]::Pattern
(Find-FlowControl 'Advanced' $invoke).Invoke()
(Find-FlowControl 'iPerf3 settings' $invoke).Invoke()
$detail = Find-FlowControl 'Receiver rates take priority. Dashed traces show sender observations.'
$destination = Find-FlowControl 'Destination' ([System.Windows.Automation.ValuePattern]::Pattern)
if ($destination.Current.Value -ne '127.0.0.1') { throw 'Expected the default loopback destination' }
# Keep the Quick Test cap and allow time for UI Automation on a busy runner.
$duration = Find-FlowControl 'Measured per leg' ([System.Windows.Automation.RangeValuePattern]::Pattern)
$duration.SetValue(10)
$timer = [Diagnostics.Stopwatch]::StartNew()
while ($duration.Current.Value -ne 10) {
    if ($timer.Elapsed.TotalSeconds -ge 2) { throw 'Unexpected upload duration' }
    Start-Sleep -Milliseconds 40
}
(Find-FlowControl 'Start test' $invoke).Invoke()
$stop = Find-FlowControl 'Stop link test' $invoke
$timer = [Diagnostics.Stopwatch]::StartNew()
while ($detail.Current.Name -notmatch '^Upload.+interval.+[1-9][0-9]*\.[0-9]+ Mbps$') {
    if ($timer.Elapsed.TotalSeconds -ge 8) { throw 'No measured upload interval' }
    Start-Sleep -Milliseconds 40
}
$stop.Invoke()
$null = Find-FlowControl 'Cancelled'
