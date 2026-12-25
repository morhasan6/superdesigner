# Signs the given target with the code-signing certificate. Called twice: once on the app folder
# (before the installer is built, so the files it embeds are signed) and once on the installer itself.
# Unsigned files can be blocked by Smart App Control and corporate EDR. Nothing runs without a certificate.
param([string]$Path = "")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Path) { $Path = Join-Path $root "dist\SuperDesigner" }
if (-not $env:WINDOWS_PFX_BASE64) { Write-Host "No signing certificate set — leaving $Path unsigned (testing only)." ; exit 0 }

$pfx = Join-Path $env:RUNNER_TEMP "cert.pfx"
[IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String($env:WINDOWS_PFX_BASE64))
$signtool = (Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" | Sort-Object FullName | Select-Object -Last 1).FullName
$ts = "http://timestamp.digicert.com"

if (Test-Path $Path -PathType Container) {
    $files = Get-ChildItem -Path $Path -Recurse -Include *.exe,*.dll,*.pyd | ForEach-Object { $_.FullName }
} else {
    $files = @($Path)
}
foreach ($batch in ($files | ForEach-Object -Begin {$b=@()} -Process {$b+=$_; if ($b.Count -ge 40){,$b; $b=@()}} -End {if($b.Count){,$b}})) {
    & $signtool sign /f $pfx /p $env:WINDOWS_PFX_PASSWORD /fd SHA256 /tr $ts /td SHA256 $batch
    if ($LASTEXITCODE -ne 0) { throw "signtool failed" }
}
Remove-Item $pfx -Force
Write-Host "signed: $Path" -ForegroundColor Green
