# Builds SuperDesigner as a compiled Nuitka standalone app (no visible Python) and packages it.
# Run on windows-latest. The heavy scan libraries are shipped beside the exe, not compiled.
param([string]$Version = "2.0.0")
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$src  = Join-Path $root "src"
$dist = Join-Path $root "dist"
$out  = Join-Path $dist "SuperDesigner"

Write-Host "== installing build + core dependencies ==" -ForegroundColor Cyan
python -m pip install --upgrade pip
python -m pip install nuitka ordered-set zstandard
python -m pip install -r (Join-Path $root "requirements-core.txt")

Write-Host "== compiling our code with Nuitka (standalone) ==" -ForegroundColor Cyan
# Only our own code is compiled. scan2/ and vendor/ are attached as data and loaded at runtime,
# so opencv/scipy/scikit-image are never fed through Nuitka.
python -m nuitka `
  --standalone --assume-yes-for-downloads --remove-output `
  --output-dir=$dist --output-filename=SuperDesigner.exe `
  --company-name="SuperDesigner" --product-name="SuperDesigner" `
  --file-version=$Version --product-version=$Version `
  --windows-console-mode=disable `
  --windows-icon-from-ico=(Join-Path $root "packaging\icon.ico") `
  --include-module=server --include-module=studio --include-module=geometry `
  --include-module=geometry_check --include-module=live_check `
  --include-module=scan_tools --include-module=report `
  --include-module=licensing --include-module=product `
  --include-package=mcp --include-package=win32com --include-package=win32 `
  --include-package=pythoncom --include-package=pywintypes `
  (Join-Path $src "main.py")

if (Test-Path (Join-Path $dist "main.dist")) { Rename-Item (Join-Path $dist "main.dist") "SuperDesigner" }

Write-Host "== building the runtime libraries (shipped beside the exe) ==" -ForegroundColor Cyan
# vendor: used by live_check/geometry_check and the scan engine
pip install --no-cache-dir --only-binary=:all: --target (Join-Path $out "vendor") -r (Join-Path $root "requirements-core.txt")
# scan2 engine source + its heavy libs
Copy-Item -Recurse (Join-Path $src "scan2") (Join-Path $out "scan2")
pip install --no-cache-dir --only-binary=:all: --target (Join-Path $out "scan2\libs") -r (Join-Path $root "requirements-scan.txt")

Write-Host "== done: $out ==" -ForegroundColor Green
