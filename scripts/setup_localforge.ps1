# Sets up LocalForge on Windows: detects the GPU tier, writes a config from the matching preset,
# checks the runtimes and connects OpenCode. Existing files are kept or backed up.
param(
    [string]$ExePath,      # localforge.exe; found automatically when it is next to this script
    [string]$Preset,       # for example 12gb-universal; default: detected
    [switch]$SkipOpenCode
)
$ErrorActionPreference = 'Stop'

if (-not $ExePath) {
    $candidates = @(
        (Join-Path $PSScriptRoot 'localforge.exe'),
        (Join-Path $PSScriptRoot '..\dist\localforge.exe'),
        (Join-Path $PSScriptRoot '..\.venv\Scripts\localforge.exe')
    )
    $ExePath = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $ExePath) {
        $command = Get-Command localforge -ErrorAction SilentlyContinue
        if ($command) { $ExePath = $command.Source }
    }
}
if (-not $ExePath -or -not (Test-Path $ExePath)) {
    Write-Host 'localforge.exe was not found. Put it next to this script or pass -ExePath.' -ForegroundColor Red
    exit 1
}
$ExePath = (Resolve-Path $ExePath).Path

$configHome = if ($env:XDG_CONFIG_HOME) { $env:XDG_CONFIG_HOME } else { Join-Path $HOME '.config' }
$config = Join-Path $configHome 'localforge\localforge.yaml'
$arguments = @('doctor', '--write-config', $config)
if ($Preset) { $arguments += @('--preset', $Preset) }
& $ExePath @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $ExePath doctor --config $config
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$report = (& $ExePath doctor --json --config $config | Out-String) | ConvertFrom-Json
if (-not $report.llama_server) {
    Write-Host 'llama-server is missing. Install llama.cpp and add it to PATH, or set llama_server.binary.' -ForegroundColor Yellow
}

if (-not $SkipOpenCode) {
    & $ExePath init-opencode --config $config
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}
Write-Host ''
Write-Host "Next: set the model paths in $config"
Write-Host "Then: & '$ExePath' serve"
