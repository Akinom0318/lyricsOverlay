<#
.SYNOPSIS
    Build dist\lyricsOverlay.exe with PyInstaller.

.DESCRIPTION
    The release workflow runs this same script, so what you get locally is what
    users download. Run it from the project directory:

        .\build.ps1

.PARAMETER SkipInstall
    Do not touch pip; use whatever is already in the current environment.
#>
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not $SkipInstall) {
    Write-Host "==> installing dependencies" -ForegroundColor Cyan
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    python -m pip install pyinstaller
}

# Stale build artefacts are the usual cause of "my change is not in the exe".
foreach ($dir in @("build", "dist")) {
    if (Test-Path $dir) {
        Write-Host "==> clearing $dir" -ForegroundColor Cyan
        Remove-Item $dir -Recurse -Force
    }
}

Write-Host "==> building" -ForegroundColor Cyan
# PyInstaller writes its progress log to stderr. With ErrorActionPreference = Stop
# PowerShell turns that into a NativeCommandError and aborts a build that is in
# fact going fine, so the exit code is what gets checked instead.
$ErrorActionPreference = "Continue"
python -m PyInstaller --noconfirm --clean lyricsOverlay.spec
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($code -ne 0) {
    throw "PyInstaller exited with $code"
}

$exe = Join-Path $PSScriptRoot "dist\lyricsOverlay.exe"
if (-not (Test-Path $exe)) {
    throw "build finished but $exe is missing"
}

$mb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host "==> done: $exe ($mb MB)" -ForegroundColor Green
