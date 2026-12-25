# PlanPilot

A compiled, licensed build of the AutoCAD connector, for selling to interior designers and architects.
It connects Claude to the drawing open in full AutoCAD on Windows: look, measure, check, scan, propose
layouts and export, always on a working copy, never touching the original.

## How it is built

- `src/` holds the product code, generated from the internal connector by `tools/derive.py`
  (it strips every studio-specific name and wires in the product identity and the license check).
- The build compiles only our own code with Nuitka (`--standalone`), so there is no visible Python:
  the user runs `PlanPilot.exe`. The heavy scan libraries (OpenCV, SciPy, scikit-image) are shipped
  beside the exe as ordinary wheels and loaded at runtime, which keeps them out of the compile.
- `.github/workflows/build.yml` runs the whole thing on a Windows runner and signs the result.

## Signing

Unsigned binaries — compiled or not — can be blocked by Smart App Control and corporate EDR, so the
build signs the exe and every bundled `.pyd`/`.dll`. Add two repository secrets and the workflow signs
automatically; without them it still builds, unsigned, for testing:

- `WINDOWS_PFX_BASE64` — the code-signing certificate (.pfx), base64-encoded
- `WINDOWS_PFX_PASSWORD` — its password

An OV certificate from DigiCert, Sectigo or GlobalSign is enough; EV is no longer needed for SmartScreen.
The name on the certificate is what the customer sees as the publisher.

## Licensing

The server lives in `../license-server`. A trial starts counting at first activation, is locked to one
computer, and one computer cannot start a second trial. The connector re-checks with the server and keeps
working for a short offline window; moving the clock back does not extend it.

## Development

Run from source (uninstalled, uses the system Python and the connector's own libraries):

    pip install -r requirements-core.txt -r requirements-scan.txt pytest httpx
    python tools/derive.py <internal-connector-folder>
    pytest
