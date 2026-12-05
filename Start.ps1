[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Local','MultiStore')][string]$Mode,
    [ValidateSet('All','Central','Edge')][string]$Component = 'All',
    [ValidateRange(0,65535)][int]$Port = 0,
    [string]$Profile,
    [string]$DeviceConfig,
    [string]$VisionPython,
    [string]$CentralPython,
    [switch]$InitializeDemo,
    [string]$PostgresBin,
    [string]$PostgresData,
    [ValidateRange(1024,65535)][int]$PostgresPort = 55481,
    [ValidateRange(1024,65535)][int]$CentralPort = 8310,
    [ValidateRange(1024,65535)][int]$MongKokPort = 5311,
    [ValidateRange(1024,65535)][int]$ShaTinPort = 5312,
    [switch]$NoBrowser,
    [switch]$Stop,
    [switch]$Check
)
$ErrorActionPreference = 'Stop'

function Get-AbsolutePath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return $null }
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Path)
}

$runtimeFile = Join-Path $PSScriptRoot '.local\runtimes.json'
$runtimes = if (Test-Path -LiteralPath $runtimeFile) {
    [IO.File]::ReadAllText($runtimeFile) | ConvertFrom-Json
}
if (-not $VisionPython) { $VisionPython = $runtimes.vision_python }
if (-not $CentralPython) { $CentralPython = $runtimes.central_python }
if (-not $VisionPython) { $VisionPython = Join-Path $PSScriptRoot '.local\vision-venv\Scripts\python.exe' }
if (-not $CentralPython) { $CentralPython = Join-Path $PSScriptRoot '.local\central-venv\Scripts\python.exe' }
$VisionPython = Get-AbsolutePath $VisionPython
$CentralPython = Get-AbsolutePath $CentralPython
$python = if ($Mode -eq 'Local' -or $Component -eq 'Edge') { $VisionPython } else { $CentralPython }
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Python executable not found: $python. Complete the Windows installation in README.md."
}

$launch = @('-B','-m','scripts.windows_start','--mode',$Mode,'--component',$Component,
    '--vision-python',$VisionPython,'--central-python',$CentralPython)
if ($Port) { $launch += @('--port', "$Port") }
if ($Profile) { $launch += @('--profile', (Get-AbsolutePath $Profile)) }
if ($DeviceConfig) { $launch += @('--device-config', (Get-AbsolutePath $DeviceConfig)) }
if ($NoBrowser) { $launch += '--no-browser' }
if ($Check) { $launch += '--check' }
if ($Stop) { $launch += '--stop' }
if ($InitializeDemo) {
    if (-not $PostgresBin -or -not $PostgresData) {
        throw 'InitializeDemo requires -PostgresBin and -PostgresData.'
    }
    $launch += @('--initialize-demo','--pg-bin',(Get-AbsolutePath $PostgresBin),
        '--pg-data',(Get-AbsolutePath $PostgresData),'--pg-port',"$PostgresPort",
        '--central-port',"$CentralPort",'--mk-port',"$MongKokPort",'--st-port',"$ShaTinPort")
}
$previous = @{}
try {
    foreach ($name in @('PYTHONUTF8','PYTHONPATH','PYTHONHOME')) {
        $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }
    $env:PYTHONUTF8 = '1'
    Remove-Item Env:\PYTHONPATH,Env:\PYTHONHOME -ErrorAction SilentlyContinue
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $python @launch
        $result = $LASTEXITCODE
    } finally { Pop-Location }
} finally {
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
exit $result
