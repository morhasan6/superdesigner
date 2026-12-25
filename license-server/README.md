# License server

Issues and verifies license keys for the AutoCAD connector.

- Trial days start at the first activation, and a key is locked to one computer.
- A computer that already used a trial cannot start another one with a new key.
- Everything (licenses, signing key, settings) is in one SQLite file: `$DATA_DIR/licenses.db`.
  Losing the signing key breaks every installed copy, so keep the backup from the admin page.

Variables: `ADMIN_PASSWORD` (12+ characters, the admin page is closed without it), `DATA_DIR` (default `/data`).

Tests: `pip install pytest httpx && pytest`
