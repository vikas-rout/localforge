# Rebuilds dist\localforge.exe from scratch and smoke-tests it.
# Usage: powershell -ExecutionPolicy Bypass -File .\scripts\build_exe.ps1
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location $root
try {
    $python = Join-Path $root '.venv\Scripts\python.exe'
    if (-not (Test-Path $python)) { throw 'No .venv found. Run "uv sync --all-extras" first.' }

    foreach ($folder in 'build', 'dist') {
        if (Test-Path $folder) { Remove-Item $folder -Recurse -Force }
    }
    # PyInstaller logs to stderr, which Windows PowerShell would treat as an error.
    $ErrorActionPreference = 'Continue'
    & $python -m PyInstaller --clean --noconfirm --log-level WARN localforge.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed with exit code $LASTEXITCODE" }

    $exe = Join-Path $root 'dist\localforge.exe'
    if (-not (Test-Path $exe)) { throw 'PyInstaller did not create dist\localforge.exe' }

    foreach ($arguments in @('--version'), @('doctor'), @('init-opencode', '--dry-run'), @('test-all')) {
        Write-Host "== localforge.exe $arguments"
        & $exe @arguments
        if ($LASTEXITCODE -ne 0) { throw "Smoke test failed: localforge.exe $arguments (exit code $LASTEXITCODE)" }
    }
    $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
    Write-Host "OK: dist\localforge.exe ($size MB), 4 of 4 smoke tests passed"
}
catch {
    Write-Host "ERROR: $_" -ForegroundColor Red
    exit 1
}
finally {
    Pop-Location
}
