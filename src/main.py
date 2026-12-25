"""Entry point of the product build: the connector behind the license check.

When compiled, the same executable also runs the background scan engine, launched as
`SuperDesigner.exe --scan-engine <job.json>` (there is no separate python to run a script)."""
from __future__ import annotations

import os
import sys

# Work already on the screen can always be saved, undone or closed, also after the license ends.
ALWAYS = {"activate_license", "license_status", "save_drawing", "end_operation", "undo_last_operation", "reject_proposal"}


def _run_scan_engine(job_path: str) -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "scan2"), os.path.join(here, "scan2", "libs"), os.path.join(here, "vendor")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    import engine
    engine.main(job_path)


def _claude_config_paths():
    """Every claude_desktop_config.json on this machine (regular and Microsoft Store installs)."""
    import glob
    paths = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        paths.append(os.path.join(appdata, "Claude", "claude_desktop_config.json"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for d in glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")):
            paths.append(os.path.join(d, "claude_desktop_config.json"))
    return paths


def _register(license_key: str = "", remove: bool = False) -> None:
    """Add (or remove) the connector in Claude Desktop so the user never edits anything by hand."""
    import json
    import product
    exe = sys.executable
    wrote = False
    for cfg in _claude_config_paths():
        folder = os.path.dirname(cfg)
        if not os.path.isdir(folder):
            if remove:
                continue
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError:
                continue
        data = {}
        if os.path.isfile(cfg):
            try:
                with open(cfg, encoding="utf-8") as f:
                    data = json.load(f) or {}
            except (ValueError, OSError):
                data = {}
        if not isinstance(data, dict):
            data = {}
        servers = data.setdefault("mcpServers", {})
        if remove:
            servers.pop(product.SLUG, None)
        else:
            entry = {"command": exe, "env": {"PYTHONIOENCODING": "utf-8"}}
            if license_key:
                entry["env"]["LICENSE_KEY"] = license_key
            servers[product.SLUG] = entry
        try:
            with open(cfg, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            wrote = True
        except OSError:
            pass
    print("removed" if remove else ("registered" if wrote else "no Claude config found"))


def main() -> None:
    if "--version" in sys.argv:
        import product
        print(product.NAME, product.VERSION)
        return
    if sys.argv[1:2] == ["--install"]:
        _register(sys.argv[2] if len(sys.argv) > 2 else "")
        return
    if sys.argv[1:2] == ["--uninstall"]:
        _register(remove=True)
        return
    if len(sys.argv) >= 3 and sys.argv[1] == "--scan-engine":
        _run_scan_engine(sys.argv[2])
        return

    import licensing
    import server

    mcp = server.mcp
    key = os.environ.get("LICENSE_KEY", "")
    lic = licensing.License("" if "${" in key else key)      # an empty setting arrives as its own placeholder

    @mcp.tool()
    def activate_license(license_key: str) -> dict:
        """Activate the connector on this computer with the license key the user received.
        Needed once. Only use a key the user gave in the conversation."""
        return lic.activate(license_key)

    @mcp.tool()
    def license_status() -> dict:
        """Whether the connector is licensed, trial or full, and until when."""
        lic.tried_at = None         # an explicit question always re-checks with the server
        return lic.status()

    manager = mcp._tool_manager
    call = manager.call_tool

    async def gated(name, arguments, *args, **kwargs):
        if name not in ALWAYS:
            lic.require()
        return await call(name, arguments, *args, **kwargs)

    manager.call_tool = gated
    mcp.run()


if __name__ == "__main__":
    main()
