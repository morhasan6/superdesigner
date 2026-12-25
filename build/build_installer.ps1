# Packages the already-built dist into a double-click Windows installer (Inno Setup).
param([string]$Version = "2.0.0")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not (Test-Path (Join-Path $root "dist\SuperDesigner\SuperDesigner.exe"))) { throw "build the app first" }

$iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) {
    choco install innosetup -y --no-progress | Out-Null
}
$env:SD_VERSION = $Version
& $iscc (Join-Path $root "packaging\installer.iss")
if ($LASTEXITCODE -ne 0) { throw "ISCC failed" }
Write-Host "installer: $root\dist\SuperDesigner-Setup.exe" -ForegroundColor Green
