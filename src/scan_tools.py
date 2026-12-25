"""v2: a full scan of a plan on a SNAPSHOT, in a separate low priority process, while the user keeps working.

scan_start -> scan_status -> scan_view (look at every picture) -> scan_judge (second check of every finding,
plus what the eye found) -> scan_report. Nothing here writes to a drawing. The engine is in scan2/.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import product

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(tempfile.gettempdir(), "superdesigner_scan")
MEMORY = os.path.join(product.data_dir(), "scan_memory.json")
KEEP_HOURS = 24
EYE_CHECKLIST = [
    "רהיט עקום, הפוך, חסר מסדרה או עומד בלי היגיון",
    "דלת חסרה בפתח, דלת שנפתחת למשהו, כיוון פתיחה לא הגיוני",
    "קיר, זכוכית או קו שנקטעים או לא נסגרים",
    "טקסט הפוך, חתוך, עולה על קו או בגודל חריג, שם חדר חסר",
    "בגיליון חשמל/תאורה: נקודה חסרה ליד פריט שיש לכל דומיו, סימון על קיר/עמוד, כיתוב שלא תואם למקום",
    "במקרא: שורה בלי סימון, סימון בלי הסבר, גובה שונה מהתוכנית, שאריות מפרויקט אחר",
]


def _load(path, default):
    try:
        with open(path, encoding="utf8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def _save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _clean_old():
    if not os.path.isdir(ROOT):
        return
    for n in os.listdir(ROOT):
        p = os.path.join(ROOT, n)
        try:
            if time.time() - os.path.getmtime(p) > KEEP_HOURS * 3600:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def _folder(scan_id: str) -> str:
    if not scan_id or os.path.basename(scan_id) != scan_id or scan_id in (".", ".."):
        raise ValueError("scan_id לא תקין")
    p = os.path.join(ROOT, scan_id)
    if not os.path.isdir(p):
        raise ValueError(f"אין סריקה {scan_id}. להתחיל עם scan_start")
    return p


def _short(i):
    return {k: i[k] for k in ("n", "state", "kind", "why", "val", "at") if i.get(k) is not None}


def _apply_memory(R, key):
    """what the user already decided in this project goes aside, with their words"""
    dec = _load(MEMORY, {}).get(key, {}).get("decisions", [])
    for i in R["findings"]:
        if i["state"] not in ("fail", "review"):
            continue
        for d in dec:
            r = d.get("radius", 60) / R["k"]
            same = d.get("kind") in (None, i["kind"])
            near = d.get("at") is None or ((i["at"][0]-d["at"][0])**2 + (i["at"][1]-d["at"][1])**2) ** .5 <= r
            if same and near and not (d.get("kind") is None and d.get("at") is None):
                i["state"], i["reason"] = "side", f"הוחלט ({d['date']}): {d['text']}"
                break
    return R


def result(folder):
    e = _load(os.path.join(folder, "error.json"), None)
    if e:
        raise RuntimeError("הסריקה נכשלה, השרטוט לא נפגע: " + e["error"])
    R = _load(os.path.join(folder, "result.json"), None)
    if R is None:
        return None
    return _apply_memory(R, _load(os.path.join(folder, "meta.json"), {}).get("key"))


def spawn(folder, job):
    _save(os.path.join(folder, "job.json"), job)
    flags = {"creationflags": 0x08000000 | 0x00004000} if os.name == "nt" else {}   # no window, below normal priority
    env = {**os.environ, "OMP_NUM_THREADS": "2", "OPENBLAS_NUM_THREADS": "2", "PYTHONIOENCODING": "utf-8"}
    env.pop("PYTHONPATH", None)
    log = open(os.path.join(folder, "log.txt"), "w", encoding="utf8")
    p = subprocess.Popen(product.scan_command(os.path.join(HERE, "scan2"), os.path.join(folder, "job.json")),
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, cwd=folder, env=env, **flags)
    log.close()
    return p


def judge(folder, R, verdicts, eye, looked):
    J = _load(os.path.join(folder, "judge.json"), {"verdicts": {}, "eye": [], "looked": {}})
    ids = {i["n"] for i in R["findings"]}
    shown = {e["id"] for e in R["eye"]}
    seen = set(_load(os.path.join(folder, "seen.json"), []))
    for v in verdicts or []:
        if int(v.get("n", -1)) not in ids:
            raise ValueError(f"אין ממצא {v.get('n')}")
        if v.get("verdict") not in ("real", "rejected", "ask"):
            raise ValueError("verdict: real / rejected / ask")
        if not str(v.get("reason", "")).strip():
            raise ValueError(f"לממצא {v['n']} חסר נימוק")
        pg = [i["n"] for i in R["findings"] if i.get("page")]
        J["verdicts"][str(int(v["n"]))] = {"verdict": v["verdict"], "reason": str(v["reason"]).strip()}
    for e in looked or []:
        if e.get("id") not in shown:
            raise ValueError(f"אין תמונה {e.get('id')}")
        if e["id"] not in seen:
            raise ValueError(f"התמונה {e['id']} עוד לא נפתחה. קודם scan_view")
        J["looked"][e["id"]] = str(e.get("note", "")).strip() or "לא נמצא דבר"
    for e in eye or []:
        if not str(e.get("what", "")).strip():
            raise ValueError("לממצא עין חסר what")
        J["eye"].append({k: e.get(k) for k in ("what", "at", "picture", "sure")})
    _save(os.path.join(folder, "judge.json"), J)
    return J


def register(mcp, S):
    from mcp.server.fastmcp import Image

    def live():
        import live_check
        return live_check

    @mcp.tool()
    @S._retry
    def scan_start(window: list[float] | None = None, layers: dict[str, str] | None = None, units: str | None = None,
                   min_passage_cm: float = 90) -> dict:
        """START HERE when the user asks to check a plan ("תבדקי את התוכנית"). Takes a snapshot of the open drawing
        (unsaved changes included; AutoCAD is busy for a few seconds only) and scans the COPY in the background,
        about 1-2 minutes, while the user keeps working. Nothing is written to their drawing.
        Which plan: the one they is looking at now; or window [x1,y1,x2,y2] in drawing units.
        layers: only to correct a layer the scan misread, {"layer name": "wall|glass|column|door|furniture|
        sanitary|electric|light|ceiling|finish|note"}; remembered for this drawing.
        Then: scan_status -> scan_view for EVERY picture -> scan_judge -> scan_report."""
        doc = S._doc()
        key = os.path.basename(S._copy_base(doc.FullName or doc.Name)).lower()
        mem = _load(MEMORY, {})
        mine = mem.setdefault(key, {})
        if layers:
            mine.setdefault("layers", {}).update(layers)
            _save(MEMORY, mem)
        near = None
        if not window and doc.ActiveSpace == 1:
            c = doc.GetVariable("VIEWCTR")
            near = [float(c[0]), float(c[1])]
        _clean_old()
        sid = dt.datetime.now().strftime("%d%m-%H%M%S")
        folder = os.path.join(ROOT, sid)
        os.makedirs(folder)
        t = time.time()
        try:
            dxf, how = live().take_snapshot(S, doc, folder)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        for f in os.listdir(folder):
            if f.lower().endswith(".dwg"):
                try:
                    os.remove(os.path.join(folder, f))
                except OSError:
                    pass
        meta = {"key": key, "drawing": doc.Name, "path": doc.FullName, "taken": dt.datetime.now().strftime("%H:%M:%S"),
                "read_from": how, "snapshot_seconds": round(time.time() - t, 1)}
        _save(os.path.join(folder, "meta.json"), meta)
        spawn(folder, {"dxf": dxf, "window": window, "near": near, "layers": mine.get("layers"), "units": units,
                       "min_passage": min_passage_cm})
        return {"scan_id": sid, **meta, "next": "אפשר להמשיך לעבוד. scan_status בעוד כדקה"}

    @mcp.tool()
    def scan_status(scan_id: str) -> dict:
        """Is the scan ready? When ready: the findings to check, the list of pictures to look at, quantities per
        legend symbol, and what was NOT read. Waits up to 25 seconds before answering 'still running'."""
        folder = _folder(scan_id)
        end = time.time() + 25
        while time.time() < end:
            R = result(folder)
            if R:
                break
            time.sleep(1)
        else:
            return {"ready": False, **_load(os.path.join(folder, "stage.json"), {})}
        jud = [i for i in R["findings"] if i["state"] in ("fail", "review")]
        return {"ready": True, "seconds": R["seconds"], "notes": R["notes"], "plan_window": R["plan_window"],
                "other_plans_in_file": R["other_plans"][:6], "to_judge": [_short(i) for i in jud],
                "finding_pages": [f"findings_{p+1}" for p in range(R["finding_pages"])],
                "pictures_to_look_at": R["eye"], "map": "heat", "eye_checklist": EYE_CHECKLIST,
                "quantities": R["quantities"], "layers_read_as": R["layers"], "unknown_layers": R["unknown_layers"],
                "unread_objects": R["unread"], "aside": sum(i["state"] in ("side", "note") for i in R["findings"]),
                "next": "scan_view לכל עמודי הממצאים ולכל תמונה ברשימה, ואז scan_judge. חשד לשכבה לא נכונה: scan_start עם layers"}

    @mcp.tool()
    def scan_view(scan_id: str, pictures: list[str]):
        """Look at pictures of the scan (up to 4 at a time): 'findings_1'.., 'heat', 'whole_layout', 'tile_1_1'..,
        'sheet_electric'.. Drawn from the file: black wall, purple glass, green door, blue furniture. In a sheet
        picture red = that sheet, grey = the layout. In heat: red under 60 cm, orange under 90, yellow under 130."""
        folder = _folder(scan_id)
        R = result(folder)
        if not R:
            raise RuntimeError("הסריקה עוד רצה")
        out = []
        seen = set(_load(os.path.join(folder, "seen.json"), []))
        for n in pictures[:4]:
            if os.path.basename(n) != n:
                raise ValueError("שם תמונה לא תקין")
            p = next((os.path.join(folder, n + x) for x in (".jpg", ".png") if os.path.isfile(os.path.join(folder, n + x))), None)
            if not p:
                raise ValueError(f"אין תמונה {n}")
            seen.add(n)
            out += [n, Image(path=p)]
        _save(os.path.join(folder, "seen.json"), sorted(seen))
        return out

    @mcp.tool()
    def scan_judge(scan_id: str, verdicts: list[dict] | None = None, looked: list[dict] | None = None,
                   eye: list[dict] | None = None) -> dict:
        """The second check. For EVERY finding in to_judge try to prove it WRONG by looking at its close-up, and
        at what the user already decided, then: verdicts [{"n":3,"verdict":"real|rejected|ask","reason":"..."}].
        Rejected ones are not deleted: they move aside with the reason. 'ask' = only the user can say.
        looked [{"id":"tile_1_1","note":"what you saw"}] after really looking at that picture with the checklist.
        eye [{"what":"...","picture":"tile_1_1","at":[x,y],"sure":true}] = things the measuring did not find;
        x,y = ruler numbers on the picture. Never report something you did not see."""
        folder = _folder(scan_id)
        R = result(folder)
        if not R:
            raise RuntimeError("הסריקה עוד רצה")
        J = judge(folder, R, verdicts, eye, looked)
        left = [i["n"] for i in R["findings"] if i["state"] in ("fail", "review") and str(i["n"]) not in J["verdicts"]]
        pics = [e["id"] for e in R["eye"] if e["id"] not in J["looked"]]
        return {"left_to_judge": left, "left_to_look": pics, "next": "scan_report" if not left and not pics else "להשלים"}

    def moved(R, nums):
        """findings whose furniture the user moved or deleted after the snapshot"""
        out = {}
        try:
            doc = S._doc()
        except Exception:
            return out
        for i in R["findings"]:
            if i["n"] not in nums:
                continue
            for h, (x, y) in (i.get("ents") or {}).items():
                try:
                    p = doc.HandleToObject(h).InsertionPoint
                    if abs(p[0]-x) + abs(p[1]-y) > .5 / R["k"]:
                        out[i["n"]] = "הפריט זז מאז הצילום"
                except Exception:
                    out[i["n"]] = "הפריט נמחק או הוחלף מאז הצילום"
        return out

    @mcp.tool()
    def scan_report(scan_id: str, allow_partial: bool = False):
        """The result for the user: a marked picture plus the lists. Refuses while findings were not judged or pictures
        were not looked at (allow_partial=true reports anyway and says what was not checked).
        Tell the user: what is wrong and where, what only they can answer, and what was NOT checked."""
        import report
        folder = _folder(scan_id)
        R = result(folder)
        if not R:
            raise RuntimeError("הסריקה עוד רצה")
        meta = _load(os.path.join(folder, "meta.json"), {})
        J = _load(os.path.join(folder, "judge.json"), {"verdicts": {}, "eye": [], "looked": {}})
        rep = report.build(R, J, meta)
        if rep["not_judged"] or rep["not_looked"]:
            if not allow_partial:
                raise RuntimeError(f"הבדיקה לא הושלמה. לא נשפטו: {rep['not_judged']}. לא נצפו: {rep['not_looked']}")
        same = False
        try:
            same = os.path.basename(S._copy_base(S._doc().FullName or S._doc().Name)).lower() == meta.get("key")
        except Exception:
            pass
        ch = moved(R, {f["n"] for f in rep["real"] + rep["ask"] if isinstance(f.get("n"), int)}) if same else {}
        for f in rep["real"] + rep["ask"]:
            if f.get("n") in ch:
                f["changed_since"] = ch[f["n"]]
        if not same:
            rep["note"] = "השרטוט שנסרק לא פעיל עכשיו, לכן לא נבדק מה השתנה מאז הצילום"
        png = os.path.join(folder, "report.jpg")
        report.draw(R, rep, meta, os.path.join(folder, "heat.png"), png)
        return [json.dumps(rep, ensure_ascii=False), Image(path=png)]

    @mcp.tool()
    def scan_decision(text: str, scan_id: str | None = None, finding: int | None = None, kind: str | None = None,
                      radius_cm: float = 60) -> str:
        """the user answered or approved something: remember it for THIS project so it is never raised again.
        Give scan_id + finding (that place only), or kind alone (every finding of that kind in the project).
        Only for the user's own decision, never your own guess. text = their words."""
        if not text.strip():
            raise ValueError("חסר text")
        at = None
        if scan_id and finding is not None:
            folder = _folder(scan_id)
            R = result(folder)
            key = _load(os.path.join(folder, "meta.json"), {})["key"]
            i = next((z for z in R["findings"] if z["n"] == int(finding)), None)
            if not i:
                raise ValueError(f"אין ממצא {finding}")
            kind, at = i["kind"], i["at"]
        elif kind:
            doc = S._doc()
            key = os.path.basename(S._copy_base(doc.FullName or doc.Name)).lower()
        else:
            raise ValueError("צריך scan_id ו-finding, או kind")
        mem = _load(MEMORY, {})
        mem.setdefault(key, {}).setdefault("decisions", []).append(
            {"text": text.strip(), "kind": kind, "at": at, "radius": radius_cm, "date": dt.date.today().strftime("%d.%m.%Y")})
        _save(MEMORY, mem)
        return "נשמר לפרויקט. לא יעלה שוב כממצא, ויופיע ברשימה הצדדית"

    @mcp.tool()
    def scan_aside(scan_id: str) -> list[dict]:
        """What was put aside (by the scan, by the second check, or by the user's decision) and why."""
        folder = _folder(scan_id)
        R = result(folder)
        J = _load(os.path.join(folder, "judge.json"), {"verdicts": {}})
        out = [{**_short(i), "reason": i.get("reason")} for i in R["findings"] if i["state"] in ("side", "note")]
        for i in R["findings"]:
            v = J["verdicts"].get(str(i["n"]))
            if v and v["verdict"] == "rejected":
                out.append({**_short(i), "reason": v["reason"]})
        return out
