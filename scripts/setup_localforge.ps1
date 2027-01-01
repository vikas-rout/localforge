# Sets up LocalForge on Windows without the desktop app: installs the engines that suit this computer,
# offers a model, writes the config and connects OpenCode. Existing files are kept or backed up.
param(
    [string]$ExePath,      # localforge.exe; found automatically when it is next to this script
    [string]$Model = 'auto',  # a file name, or none
    [switch]$Yes,          # download without asking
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

$arguments = @('setup', '--model', $Model)
if ($Yes) { $arguments += '--yes' }
if ($SkipOpenCode) { $arguments += '--no-opencode' }
& $ExePath @arguments
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Start it with: & '$ExePath' serve"
