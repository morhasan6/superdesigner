"""Product identity and runtime paths in one place. To rename the product, change NAME/SLUG and rebuild."""
import os
import sys

NAME = "SuperDesigner"
SLUG = "superdesigner"
VERSION = "2.0.0"
LICENSE_SERVER = "https://license-server-production-a694a05b.up.railway.app"
PUBLIC_KEY = "35d93d7ae17466399f1c04f5126bb90172fbedbf3fab90ffd504725a61995bbf"

INSTRUCTIONS = (
    "Works on the drawing open in full AutoCAD on this Windows computer (not AutoCAD LT). Answer in the user's "
    "language. Look at the drawing before measuring or advising. The original file is never edited: call "
    "open_working_copy before any change. If a tool says a license is needed, ask the user for the key they received "
    "and call activate_license. Accessibility and egress numbers are a preliminary check, not a professional approval."
)


def frozen() -> bool:
    """True in the compiled (Nuitka) build, False when running from source in development."""
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals() or hasattr(sys, "__compiled__")


def app_dir() -> str:
    """The folder the program runs from (the dist folder when compiled)."""
    return os.path.dirname(os.path.abspath(sys.argv[0] if frozen() else __file__))


def data_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else os.environ.get("XDG_STATE_HOME")
    path = os.path.join(base or os.path.expanduser("~"), NAME)
    os.makedirs(path, exist_ok=True)
    return path


def scan_command(scan2_dir: str, job_path: str) -> list:
    """How the background scan engine is launched. Compiled: the same exe re-entered with a flag
    (there is no python to run a .py). From source: python running scan2/engine.py."""
    if frozen():
        return [sys.executable, "--scan-engine", job_path]
    return [sys.executable, "-u", os.path.join(scan2_dir, "engine.py"), job_path]
