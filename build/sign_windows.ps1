# Signs SuperDesigner.exe and every bundled .pyd/.dll with the code-signing certificate.
# Unsigned files (even compiled) can be blocked by Smart App Control and corporate EDR, so the
# whole payload is signed, not just the entry exe. Nothing here runs when no certificate is set.
$ErrorActionPreference = "Stop"
$out = Join-Path (Split-Path -Parent $PSScriptRoot) "dist\SuperDesigner"
if (-not $env:WINDOWS_PFX_BASE64) { Write-Host "No signing certificate set — shipping unsigned (for testing only)." ; exit 0 }

$pfx = Join-Path $env:RUNNER_TEMP "cert.pfx"
[IO.File]::WriteAllBytes($pfx, [Convert]::FromBase64String($env:WINDOWS_PFX_BASE64))
$signtool = (Get-ChildItem "${env:ProgramFiles(x86)}\Windows Kits\10\bin\*\x64\signtool.exe" | Sort-Object FullName | Select-Object -Last 1).FullName
$ts = "http://timestamp.digicert.com"
$files = Get-ChildItem -Path $out -Recurse -Include *.exe,*.dll,*.pyd | ForEach-Object { $_.FullName }

# sign in batches; timestamp so signatures stay valid after the certificate expires
foreach ($batch in ($files | ForEach-Object -Begin {$i=0;$b=@()} -Process {$b+=$_; if (($b.Count) -ge 40){,$b; $b=@()}} -End {if($b.Count){,$b}})) {
  & $signtool sign /f $pfx /p $env:WINDOWS_PFX_PASSWORD /fd SHA256 /tr $ts /td SHA256 $batch
  if ($LASTEXITCODE -ne 0) { throw "signtool failed" }
}
Remove-Item $pfx -Force
& $signtool verify /pa (Join-Path $out "SuperDesigner.exe")
Write-Host "signed and verified" -ForegroundColor Green
