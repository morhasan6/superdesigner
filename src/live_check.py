"""Full geometry check on the drawing that is open in AutoCAD .

Takes a temporary DXF snapshot (unsaved changes included), measures it with geometry_check.py
and can mark the findings on layer PLAN-CHECK in a working copy.
The open drawing is never saved, renamed or changed by the check itself.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

import product

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILES = os.path.join(product.data_dir(), "check_profiles.json")
MARK_LAYER = "PLAN-CHECK"


def _engine():
    vendor = os.path.join(HERE, "vendor")
    if vendor not in sys.path:
        sys.path.append(vendor)
    import geometry_check
    return geometry_check


def _profiles() -> dict:
    try:
        with open(PROFILES, encoding="utf8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def to_dxf(acad, dwg, dxf):
    """DWG file -> DXF through AutoCAD's own background reader (no window, no open document touched)."""
    db = acad.GetInterfaceObject("ObjectDBX.AxDbDocument." + str(acad.Version).split(".")[0])
    db.Open(dwg)
    db.DxfOut(dxf)

def selection(S, doc, mode=None):
    name = f"PLAN_CHECK_{os.getpid()}"
    try:
        doc.SelectionSets.Item(name).Delete()
    except Exception:
        pass
    sset = doc.SelectionSets.Add(name)
    if mode is not None:
        pythoncom, client = S._com()
        codes = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I2, (410,))
        values = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, ("Model",))
        sset.Select(mode, pythoncom.Missing, pythoncom.Missing, codes, values)
    return sset

def take_snapshot(S, doc, folder):
    """Temporary DXF of the open drawing. Returns (path, how)."""
    acad, path = S._acad(), doc.FullName
    dwg, dxf = os.path.join(folder, "live.dwg"), os.path.join(folder, "live.dxf")
    errors = []
    try:
        if doc.Saved and path and os.path.isfile(path) and path.lower().endswith(".dwg"):
            shutil.copy2(path, dwg)
            how = "עותק של הקובץ השמור"
        else:
            sset = selection(S, doc, 5)        # 5 = everything in model space
            try:
                doc.Wblock(dwg, sset)       # writes a separate file from memory
            finally:
                sset.Delete()
            how = "השרטוט הפתוח כולל שינויים שלא נשמרו"
        to_dxf(acad, dwg, dxf)
        if os.path.isfile(dxf):
            return dxf, how
    except Exception as exc:
        errors.append(str(exc))
    if S._is_working_copy(doc):             # never tried on an original drawing
        sset = selection(S, doc)
        try:
            doc.Export(os.path.join(folder, "export"), "DXF", sset)
        except Exception as exc:
            errors.append(str(exc))
        finally:
            sset.Delete()
        if doc.FullName != path:
            raise RuntimeError(f"שם השרטוט הפתוח השתנה ל-{doc.FullName}. לא לשמור, ולפתוח מחדש את {path}")
        out = os.path.join(folder, "export.dxf")
        if os.path.isfile(out):
            return out, "ייצוא מעותק העבודה"
    raise RuntimeError("לא הצלחתי ליצור עותק זמני לבדיקה. השרטוט לא השתנה. " + " | ".join(errors))


def register(mcp, S):
    def wipe(doc):
        old = [e for e in doc.ModelSpace if e.Layer.upper() == MARK_LAYER]
        for e in old:
            e.Delete()
        return len(old)

    def draw_marks(doc, issues, k):
        own = not S._state["op_open"]
        if own:
            doc.StartUndoMark()
        try:
            wipe(doc)
            doc.Layers.Add(MARK_LAYER).color = 1
            n = 0
            for i in issues:
                if "at" not in i:
                    continue
                x, y = i["at"]
                ring = doc.ModelSpace.AddCircle(S._pt(x, y), 25 / k)
                text = doc.ModelSpace.AddText(str(i["n"]), S._pt(x + 28 / k, y + 10 / k), 20 / k)
                ring.Layer = text.Layer = MARK_LAYER
                n += 1
            return n
        finally:
            if own:
                doc.EndUndoMark()

    @mcp.tool()
    @S._retry
    def full_check(
        layers: dict[str, list[str]] | None = None,
        rooms: list[dict] | None = None,
        routes: list[dict] | None = None,
        window: list[float] | None = None,
        chair_blocks: str | None = None,
        door_min_cm: float | None = None,
        units: str | None = None,
        mark: bool = False,
    ) -> dict:
        """FULL geometry check of the OPEN drawing, unsaved changes included. Run before delivery;
        for a quick check while placing furniture use check_layout. Measures real block outlines:
        furniture on furniture / column / wall, blocked door swings, net width along a route with its
        narrowest point, net room area and depth, unclosed walls, and what could not be read.
        Coordinates (window, at, points, results) are in DRAWING UNITS; widths in cm, areas in m2.
        - layers: {"walls":[..],"glass":[..],"columns":[..],"doors":[..],"furniture":[..],"chairs":[..]}.
          [] = confirmed that there are none. Remembered per drawing. If never given they are only
          GUESSED by name: show the guess to the user, confirm, then pass it here.
        - rooms: [{"id":"R1","at":[x,y],"area":[12,15],"min_depth":310}]  (area / min_depth optional)
        - routes: [{"id":"corridor","points":[[x,y],[x,y]],"min_cm":130}]  points on the aisle centre line
        - window [x1,y1,x2,y2]: needed when model space holds several copies of the plan
        - chair_blocks: regex of chair block names (a chair under a table is fine)
        - units: mm/cm/m/in, only when the drawing's own units are wrong or missing
        - mark=true: numbered circles on layer PLAN-CHECK. Working copy only, replaces earlier marks.
        "missing" means NOT CHECKED, never OK. Look with view_drawing before relying on the result."""
        gc = _engine()
        doc = S._doc()
        key = os.path.basename(S._copy_base(doc.FullName or doc.Name)).lower()
        known = _profiles()
        mine = known.get(key, {})
        names = [l.Name for l in doc.Layers]
        source = "נבחרו בבדיקה הזאת"
        if layers is not None:
            wrong = set(layers) - set(gc.CATS)
            if wrong:
                raise ValueError(f"קטגוריות לא מוכרות: {sorted(wrong)}. אפשר: {gc.CATS}")
            have = {gc.base_layer(n) for n in names}
            lost = [n for v in layers.values() for n in v if gc.base_layer(n) not in have]
            if lost:
                raise ValueError(f"שכבות שלא קיימות בשרטוט: {lost}")
        elif mine.get("layers"):
            layers, source = mine["layers"], "אושרו בבדיקה קודמת"
        else:
            source = "ניחוש לפי שמות"
            layers = {}
            for n in names:
                c = gc.guess(n)
                if c:
                    layers.setdefault(c, []).append(n)
        chair_blocks = chair_blocks or mine.get("chair_blocks") or "chair|כיסא|כסא"
        units = units or mine.get("units")
        k = gc.NAMED[units] if units else gc.CM.get(doc.GetVariable("INSUNITS"))
        if not k:
            raise ValueError("לשרטוט אין יחידות מוגדרות. לבדוק מידה ידועה ולהעביר units")
        box = [min(window[0], window[2]), min(window[1], window[3]), max(window[0], window[2]), max(window[1], window[3])] if window else None
        ox, oy = box[:2] if box else (0.0, 0.0)
        cm = lambda p: [(p[0] - ox) * k, (p[1] - oy) * k]
        back = lambda p: [round(p[0] / k + ox, 2), round(p[1] / k + oy, 2)]
        unit_name = units or {v: n for n, v in gc.NAMED.items()}[k]
        with tempfile.TemporaryDirectory(prefix="plan_check_", ignore_cleanup_errors=True) as folder:
            dxf, how = take_snapshot(S, doc, folder)
            report, _ = gc.check({
                "dxf": dxf, "units": unit_name, "origin": [ox, oy], "bbox": box, "layers": layers,
                "chair_blocks": chair_blocks, "door_min_cm": door_min_cm,
                "rooms": [{**r, "at": cm(r["at"]), "poly": None} for r in rooms or []],
                "routes": [{**r, "points": [cm(p) for p in r["points"]]} for r in routes or []]})
        issues = report["issues"]
        if source == "ניחוש לפי שמות":
            issues.append({"state": "missing", "id": "layers", "reason": "שיוך השכבות הוא ניחוש. לאשר עם המשתמש ולהעביר layers"})
            if report["status"] != "fail":
                report["status"] = "missing"
        for n, i in enumerate(issues, 1):
            i["n"] = n
            if "at" in i:
                i["at"] = back(i["at"])
        for d in report["measured"].get("doors", []):
            d["at"] = back(d["at"])
        for r in report["measured"].get("routes", {}).values():
            if r["narrowest_at"]:
                r["narrowest_at"] = back(r["narrowest_at"])
        out = {"drawing": doc.Name, "read_from": how, "status": report["status"], "total_issues": len(issues),
               "issues": issues[:150], "measured": report["measured"], "layers": layers, "layers_source": source}
        if source == "נבחרו בבדיקה הזאת":
            known[key] = {"layers": layers, "chair_blocks": chair_blocks, "units": units}
            try:
                with open(PROFILES, "w", encoding="utf8") as f:
                    json.dump(known, f, ensure_ascii=False, indent=2)
            except OSError as exc:
                out["note"] = f"שיוך השכבות לא נשמר: {exc}"
        if mark:
            out["marked"] = draw_marks(doc, issues, k)
        return out

    @mcp.tool()
    @S._retry
    def clear_check_marks() -> str:
        """Delete the numbered marks that full_check drew on layer PLAN-CHECK (working copy only)."""
        return f"נמחקו {wipe(S._doc())} סימונים"
