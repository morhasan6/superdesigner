"""Build the product sources from the internal (version 2) connector.

    python tools/derive.py <folder of the internal connector>

Every FILE replacement must match or the script stops, so a change in the internal version cannot slip
through unnoticed. A shared COMMON pass neutralises studio-specific wording, and a leftover detector fails
the build if anything studio-specific remains."""
import pathlib
import re
import sys

SRC = pathlib.Path(sys.argv[1])
OUT = pathlib.Path(__file__).resolve().parent.parent / "src"

# applied to every file
COMMON = [
    (r"\bBar's or Mor's\b", "the user's"),
    (r"\bBar\b", "the user"), (r"\bMor\b", "the user"),
    (r"Studio the user & Eden", "interior designers and architects"),
    (r"\bshe\b", "they"), (r"\bher\b", "their"),
    ("BE-CHECK", "PLAN-CHECK"), ("BE_CHECK_", "PLAN_CHECK_"), ("be_check_", "plan_check_"), ("be_scan", "superdesigner_scan"),
    ("בר יכולה להמשיך לעבוד", "אפשר להמשיך לעבוד"),
    ("בר החליטה", "הוחלט"), ("לאשר עם בר", "לאשר עם המשתמש"), ("לשאול את בר", "לשאול את המעצבת"),
    ("Claude/the user can override", "the user can override"),
]
# per file: structural changes that MUST match
FILES = {
    "server.py": [
        ("כנראה בר ערכה אותם", "כנראה נערכו ידנית ב-AutoCAD"),
        ("בר צריכה לפתוח את החלון", "צריך לפתוח את החלון"),
        ("בר צריכה לשמור אותו קודם", "צריך לשמור אותו קודם"),
        ("בקשי מבר לשמור \\(Ctrl\\+S\\) ואז שוב, או ignore_unsaved=true אם היא מסכימה",
         "צריך לשמור (Ctrl+S) ואז לנסות שוב, או ignore_unsaved=true באישור המשתמש"),
        ("if she agrees", "if they agree"),
        ("כנראה בר עבדה בו. לא ביטלתי כלום כדי לא לבטל לה עבודה", "כנראה נערך ידנית. לא ביטלתי כלום כדי לא לבטל עבודה"),
        (r'os\.path\.join\(os\.path\.dirname\(os\.path\.abspath\(__file__\)\), "journal\.jsonl"\)',
         'os.path.join(product.data_dir(), "journal.jsonl")'),
        (r"from mcp\.server\.fastmcp import FastMCP\n", "from mcp.server.fastmcp import FastMCP\n\nimport product\n"),
        (r'mcp = FastMCP\("autocad"\)', "mcp = FastMCP(product.NAME, instructions=product.INSTRUCTIONS)"),
        (r"(?s)@mcp\.tool\(\)\n@_retry\ndef run_command\(.*?(?=\n@mcp\.tool\(\)|\n# -{10,})", ""),
        (r'"save_drawing", "run_command",', '"save_drawing",'),
        (r'\n\nif __name__ == "__main__":\n    mcp\.run\(\)\n', "\n"),
    ],
    "studio.py": [],
    "geometry.py": [],
    "geometry_check.py": [(r"\|\^BE-\[A-Z\]\+\$", "")],
    "report.py": [],
    "live_check.py": [
        (r"\(v1\.3, snapshot shared with scan_tools since v2\.0\)", ""),
        (r"\n\(shared with the be-designs-partner skill\) ", "\n"),
        ("לאשר עם בר ולהעביר", "לאשר עם המשתמש ולהעביר"),
        (r"HERE = os\.path\.dirname\(os\.path\.abspath\(__file__\)\)\n",
         "import product\n\nHERE = os.path.dirname(os.path.abspath(__file__))\n"),
        (r'PROFILES = os\.path\.join\(HERE, "check_profiles\.json"\)',
         'PROFILES = os.path.join(product.data_dir(), "check_profiles.json")'),
    ],
    "scan_tools.py": [
        (r"import tempfile\nimport time\n", "import tempfile\nimport time\n\nimport product\n"),
        (r'MEMORY = os\.path\.join\(HERE, "scan_memory\.json"\)',
         'MEMORY = os.path.join(product.data_dir(), "scan_memory.json")'),
        (r'p = subprocess\.Popen\(\[sys\.executable, "-u", os\.path\.join\(HERE, "scan2", "engine\.py"\), os\.path\.join\(folder, "job\.json"\)\],',
         'p = subprocess.Popen(product.scan_command(os.path.join(HERE, "scan2"), os.path.join(folder, "job.json")),'),
    ],
    "scan2/autorole.py": [],
    "scan2/checks.py": [],
    "scan2/engine.py": [],
    "scan2/laser.py": [],
    "scan2/plan_eye.py": [],
}
LEFT = re.compile(r"\bBar\b|\bEden\b|Studio Bar|be-designs|\bBE-[A-Z]|be_scan|\bMor\b|ACAD_MCP|(?<![\u05d0-\u05ea])בר(?![\u05d0-\u05ea])|עדן|מעצבת-על")

(OUT / "scan2").mkdir(parents=True, exist_ok=True)
for name, rules in FILES.items():
    text = (SRC / name).read_text(encoding="utf-8")
    for rx, new in rules:
        text, n = re.subn(rx, lambda m: new, text)
        if not n:
            sys.exit(f"{name}: no match for {rx!r}")
    for rx, new in COMMON:
        text = re.sub(rx, new, text)
    bad = [f"{name}:{i}: {l.strip()}" for i, l in enumerate(text.splitlines(), 1)
           if LEFT.search(l) and "reception" not in l]   # the furniture height-hints line lists a bar counter
    if bad:
        sys.exit("studio wording left:\n" + "\n".join(bad[:40]))
    compile(text, name, "exec")
    (OUT / name).write_text(text, encoding="utf-8", newline="\n")
    print("ok", name)
