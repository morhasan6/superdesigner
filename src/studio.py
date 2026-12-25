"""
Studio tools for interior designers and architects (interior design), registered on the main
AutoCAD MCP server. Everything here works in full AutoCAD 2021 via COM.

S = the server module (helpers: _doc, _acad, _pt, _bbox, _describe, _retry,
_apply_layer, _space, _state, PROPOSAL_PREFIX, _INSUNITS, _com, _ent_by_handle).
"""

from __future__ import annotations

import csv
import datetime as dt
import html
import json
import math
import os
import time
from typing import Any

import geometry as G

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WALL_HINTS = ("WALL", "קיר", "קירות", "A-WALL", "BLOCKWORK", "GYPSUM", "גבס")
DOOR_HINTS = ("DOOR", "דלת", "דלתות")
WINDOW_HINTS = ("WINDOW", "חלון", "חלונות", "GLAZ")
LIGHT_HINTS = ("LITE", "LIGHT", "LUM", "תאורה", "גוף תאורה", "ספוט", "SPOT")
ROOM_HINTS = ("ROOM", "AREA", "SPACE", "חדר", "שטח", "חלל")

# Typical heights (cm) for the 3D view, by keyword in block name.
HEIGHTS = [
    (("ארון", "cabinet", "closet", "wardrobe", "storage", "מדף", "shelf", "ספרייה", "locker"), 200),
    (("דלפק", "counter", "bar", "reception", "קבלה", "בר"), 110),
    (("ספה", "sofa", "couch", "armchair", "כורסה"), 85),
    (("כיסא", "chair", "seat", "stool", "שרפרף"), 90),
    (("מיטה", "bed"), 55),
    (("שולחן", "table", "desk", "עמדה", "workstation"), 75),
    (("מטבח", "kitchen", "sink", "כיור", "fridge", "מקרר", "oven", "תנור"), 90),
    (("עציץ", "plant", "tree"), 120),
    (("toilet", "wc", "אסלה"), 45),
]

# Candidate Israeli values (cm). MUST be verified against Nevo / SII (ת"י 1918)
# and signed by a מורשה נגישות before use in a real project.
ACCESS_PROFILES = {
    "existing": {  # תקנות התאמות נגישות - בניין קיים / טופס בדיקה עצמית ת"א
        "label": "בניין קיים (תקנות 2011)",
        "min_passage": 90, "min_door": 75, "turning_diameter": 150,
    },
    "new": {  # ת"י 1918-1
        "label": "בניין חדש (ת\"י 1918-1)",
        "min_passage": 130, "min_door": 80, "turning_diameter": 150,
    },
}
VERIFY_NOTE = ("ערכים מועמדים בלבד מתוך עותקים משניים של התקנות. חובה לאמת מול נבו / "
               "מכון התקנים ולקבל חתימת מורשה נגישות (וליציאות - יועץ בטיחות).")

# Occupant load (m² per person) - candidate values, תקנות התכנון והבנייה חלק ג' (2008 text)
OCCUPANT_LOAD = {"office": 10.0, "restaurant": 1.0, "retail_ground": 3.0, "retail_upper": 6.0}


def _hint(name: str, hints) -> bool:
    u = (name or "").upper()
    return any(h.upper() in u for h in hints)


def _base_layer(layer: str, prefix: str) -> str:
    return layer[len(prefix):] if layer.upper().startswith(prefix) else layer


def _height_for(name: str) -> float:
    low = (name or "").lower()
    for keys, h in HEIGHTS:
        if any(k.lower() in low for k in keys):
            return h
    return 80


def register(mcp, S):  # noqa: C901 - one place for all studio tools
    def _doc():
        return S._doc()

    def _acad():
        return S._acad()

    def _pt(x, y, z=0.0):
        return S._pt(x, y, z)

    _bbox, _describe = S._bbox, S._describe
    _retry, _apply_layer, _space, _state = S._retry, S._apply_layer, S._space, S._state
    PREFIX = S.PROPOSAL_PREFIX

    def cm_per_unit(doc) -> float:
        return G.CM_PER_UNIT.get(doc.GetVariable("INSUNITS"), 1.0)

    # ---------------- block geometry (oriented boxes) ----------------------

    _local_cache: dict[str, Any] = {}

    def _local_extents(doc, block_name: str):
        key = f"{doc.Name}|{block_name}"
        if key in _local_cache:
            return _local_cache[key]
        ext = None
        try:
            blk = doc.Blocks.Item(block_name)
            org = blk.Origin
            xs, ys = [], []
            for e in blk:
                try:
                    lo, hi = e.GetBoundingBox()
                except Exception:
                    continue
                if e.ObjectName in ("AcDbAttributeDefinition",):
                    continue
                xs += [lo[0] - org[0], hi[0] - org[0]]
                ys += [lo[1] - org[1], hi[1] - org[1]]
            if xs:
                ext = (min(xs), min(ys), max(xs), max(ys))
        except Exception:
            ext = None
        _local_cache[key] = ext
        return ext

    def block_poly(doc, ent):
        """Oriented outline of a block reference (falls back to its bbox)."""
        ext = _local_extents(doc, ent.Name)  # ent.Name = actual (anonymous) def for dynamic blocks
        if ext:
            ip = ent.InsertionPoint
            return G.obb(ext[0], ext[1], ext[2], ext[3], ip[0], ip[1],
                         ent.XScaleFactor, ent.YScaleFactor, ent.Rotation)
        bb = _bbox(ent)
        if not bb:
            return None
        return [(bb[0], bb[1]), (bb[2], bb[1]), (bb[2], bb[3]), (bb[0], bb[3])]

    def segments_of(ent):
        n = ent.ObjectName
        if n == "AcDbLine":
            s, e = ent.StartPoint, ent.EndPoint
            return [(s[0], s[1], e[0], e[1])]
        if n == "AcDbPolyline":
            c = list(ent.Coordinates)
            pts = [(c[i], c[i + 1]) for i in range(0, len(c), 2)]
            if ent.Closed:
                pts.append(pts[0])
            return [(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]) for i in range(len(pts) - 1)]
        return []

    def overlaps(bb, window):
        if not window or not bb:
            return True
        x1, y1 = min(window[0], window[2]), min(window[1], window[3])
        x2, y2 = max(window[0], window[2]), max(window[1], window[3])
        return not (bb[2] < x1 or bb[0] > x2 or bb[3] < y1 or bb[1] > y2)

    def collect(doc, window=None, furniture_layers=None, wall_layers=None, door_layers=None,
                room_layers=None, max_item_cm=700):
        """One pass over model space -> walls, doors, furniture, rooms, texts."""
        cm = cm_per_unit(doc)
        fl = {l.upper() for l in furniture_layers} if furniture_layers else None
        wl = {l.upper() for l in wall_layers} if wall_layers else None
        dl = {l.upper() for l in door_layers} if door_layers else None
        rl = {l.upper() for l in room_layers} if room_layers else None
        sc: dict[str, list] = {"furniture": [], "walls": [], "door_arcs": [], "door_blocks": [],
                               "rooms": [], "texts": [], "windows": [], "lights": []}
        max_u = max_item_cm / cm
        for ent in doc.ModelSpace:
            bb = _bbox(ent)
            if bb is None or not overlaps(bb, window):
                continue
            lay = ent.Layer
            base = _base_layer(lay, PREFIX)
            n = ent.ObjectName
            is_wall = (base.upper() in wl) if wl else _hint(base, WALL_HINTS)
            is_door = (base.upper() in dl) if dl else _hint(base, DOOR_HINTS)
            try:
                if n == "AcDbBlockReference":
                    bname = ent.EffectiveName
                    if is_door or _hint(bname, DOOR_HINTS):
                        sc["door_blocks"].append({"handle": ent.Handle, "name": bname, "bbox": tuple(bb),
                                                  "poly": block_poly(doc, ent)})
                    elif _hint(base, LIGHT_HINTS) or _hint(bname, LIGHT_HINTS):
                        sc["lights"].append({"handle": ent.Handle, "name": bname, "layer": lay,
                                             "poly": block_poly(doc, ent), "bbox": tuple(bb),
                                             "proposal": lay.upper().startswith(PREFIX)})
                    elif _hint(base, WINDOW_HINTS) or _hint(bname, WINDOW_HINTS):
                        sc["windows"].append({"handle": ent.Handle, "name": bname, "poly": block_poly(doc, ent)})
                    elif is_wall:
                        continue
                    elif fl is None or base.upper() in fl:
                        if (bb[2] - bb[0]) > max_u or (bb[3] - bb[1]) > max_u:
                            continue  # title blocks, whole-plan blocks
                        sc["furniture"].append({
                            "handle": ent.Handle, "name": bname, "layer": lay,
                            "poly": block_poly(doc, ent), "bbox": tuple(bb),
                            "proposal": lay.upper().startswith(PREFIX),
                        })
                elif is_wall:
                    sc["walls"].extend(segments_of(ent))
                elif n == "AcDbArc":
                    r_cm = ent.Radius * cm
                    if is_door or 50 <= r_cm <= 130:
                        c = ent.Center
                        sc["door_arcs"].append({"handle": ent.Handle, "c": (c[0], c[1]), "r": ent.Radius,
                                                "a0": math.degrees(ent.StartAngle), "a1": math.degrees(ent.EndAngle)})
                elif n == "AcDbPolyline" and ent.Closed:
                    is_room = (base.upper() in rl) if rl else _hint(base, ROOM_HINTS)
                    if is_room:
                        c = list(ent.Coordinates)
                        sc["rooms"].append({"handle": ent.Handle, "layer": lay,
                                            "poly": [(c[i], c[i + 1]) for i in range(0, len(c), 2)]})
                elif n in ("AcDbText", "AcDbMText"):
                    ip = ent.InsertionPoint
                    txt = ent.TextString
                    if n == "AcDbMText":
                        txt = _plain_mtext(txt)
                    sc["texts"].append({"text": txt.strip(), "x": ip[0], "y": ip[1], "bbox": tuple(bb)})
            except Exception:
                continue
        return sc

    def _plain_mtext(s: str) -> str:
        import re
        s = re.sub(r"\\[A-Za-z][^;\\{}]*;", "", s)
        s = s.replace("\\P", " ").replace("{", "").replace("}", "")
        return s

    def room_name(room, texts) -> str:
        best = None
        for t in texts:
            cx = (t["bbox"][0] + t["bbox"][2]) / 2
            cy = (t["bbox"][1] + t["bbox"][3]) / 2
            if G.point_in_poly(cx, cy, room["poly"]) and t["text"] and not _looks_like_area(t["text"]):
                if best is None or len(t["text"]) < len(best):
                    best = t["text"]
        return best or ""

    def _looks_like_area(t: str) -> bool:
        tl = t.lower()
        return "m²" in tl or "m2" in tl or 'מ"ר' in t or "מר" == t.strip()

    def label(f):
        return f"{f['name']} ({f['handle']})"

    # ======================================================================
    # Checks
    # ======================================================================

    @mcp.tool()
    @_retry
    def check_layout(
        min_passage_cm: float = 90,
        min_wall_gap_cm: float = 0,
        window: list[float] | None = None,
        furniture_layers: list[str] | None = None,
        wall_layers: list[str] | None = None,
        door_layers: list[str] | None = None,
        proposal_only: bool = False,
        ignore_small_cm: float = 65,
    ) -> dict:
        """Check a furniture layout using the REAL rotated outline of every block:
        overlaps (collisions), tight passages (< min_passage_cm, only between
        items that face each other; chairs/small items under ignore_small_cm are
        left out of passages), wall_hits (furniture crossing a wall or closer than
        min_wall_gap_cm), door_swing_blocked. Wall/door layers are guessed by name
        (WALL/קיר, DOOR/דלת) unless given. Sizes in cm whatever the drawing units.
        proposal_only=True reports only problems that involve Claude's proposal."""
        doc = _doc()
        cm = cm_per_unit(doc)
        sc = collect(doc, window, furniture_layers, wall_layers, door_layers)
        furn = [f for f in sc["furniture"] if f["poly"]]
        passage, wall_gap, small_u = min_passage_cm / cm, min_wall_gap_cm / cm, ignore_small_cm / cm

        def small(f):
            bb = G.poly_bbox(f["poly"])
            return (bb[2] - bb[0]) < small_u and (bb[3] - bb[1]) < small_u

        def r(v):
            return round(v * cm, 1)

        overlaps_, tight, wall_hits, door_hits, small_ov = [], [], [], [], []
        for i in range(len(furn)):
            a = furn[i]
            ia = G.shrink_poly(a["poly"], 0.5 / cm)
            for j in range(i + 1, len(furn)):
                b = furn[j]
                if proposal_only and not (a["proposal"] or b["proposal"]):
                    continue
                if G.polys_overlap(ia, G.shrink_poly(b["poly"], 0.5 / cm)):
                    if small(a) or small(b):
                        small_ov.append({"a": label(a), "b": label(b)})  # chair under table etc.
                    else:
                        overlaps_.append({"a": label(a), "b": label(b)})
                    continue
                if small(a) or small(b):
                    continue
                g = G.facing_gap_poly(a["poly"], b["poly"], 10 / cm)
                if g is not None and g < passage:
                    tight.append({"a": label(a), "b": label(b), "gap_cm": r(g)})
        for f in furn:
            if proposal_only and not f["proposal"]:
                continue
            inner = G.shrink_poly(f["poly"], min(1.0 / cm, 5))
            for s in sc["walls"]:
                if G.seg_hits_poly(s, inner):
                    wall_hits.append({"item": label(f), "problem": "חוצה קיר"})
                    break
                if wall_gap > 0:
                    d = min(G.point_seg_dist(x, y, s) for x, y in f["poly"])
                    if d < wall_gap:
                        wall_hits.append({"item": label(f), "problem": f"{r(d)} ס\"מ מהקיר"})
                        break
            for d in sc["door_arcs"]:
                if any(G.point_in_poly(*_sector_pt(d, k), inner) for k in range(60)) or any(
                    _in_sector(d, x, y) for x, y in inner
                ):
                    door_hits.append({"item": label(f), "door": f"קשת דלת {d['handle']}"})
            for d in sc["door_blocks"]:
                if d["poly"] and G.polys_overlap(inner, d["poly"]):
                    door_hits.append({"item": label(f), "door": f"בלוק דלת {d['name']} ({d['handle']})"})
        return {
            "ok": not (overlaps_ or tight or wall_hits or door_hits),
            "checked": {"furniture": len(furn), "wall_segments": len(sc["walls"]),
                        "door_arcs": len(sc["door_arcs"]), "door_blocks": len(sc["door_blocks"])},
            "units": f"1 drawing unit = {cm} cm",
            "overlaps": overlaps_[:100],
            "tight_passages": sorted(tight, key=lambda t: t["gap_cm"])[:100],
            "wall_hits": wall_hits[:100],
            "door_swing_blocked": door_hits[:100],
            "small_item_overlaps": small_ov[:100],
            "small_note": "חפיפות של פריטים קטנים (כיסא מתחת לשולחן) - לרוב תקין, מוצג לידיעה.",
            "hint": "" if sc["walls"] else "לא נמצאו שכבות קירות - העבר wall_layers (ראה list_layers).",
        }

    def _in_sector(d, x, y):
        dx, dy = x - d["c"][0], y - d["c"][1]
        if math.hypot(dx, dy) > d["r"]:
            return False
        a = math.degrees(math.atan2(dy, dx)) % 360
        a0, a1 = d["a0"] % 360, d["a1"] % 360
        return a0 <= a <= a1 if a0 <= a1 else (a >= a0 or a <= a1)

    def _sector_pt(d, k):
        """Sample points inside a door swing sector (for exact polygon tests)."""
        a0, a1 = math.radians(d["a0"]), math.radians(d["a1"])
        if a1 < a0:
            a1 += 2 * math.pi
        a = a0 + (a1 - a0) * ((k % 12) + 0.5) / 12
        f = (k // 12 + 1) / 5.0
        return d["c"][0] + d["r"] * f * math.cos(a), d["c"][1] + d["r"] * f * math.sin(a)

    @mcp.tool()
    @_retry
    def check_accessibility(
        profile: str = "existing",
        room_layers: list[str] | None = None,
        window: list[float] | None = None,
        wall_layers: list[str] | None = None,
        furniture_layers: list[str] | None = None,
    ) -> dict:
        """Accessibility pre-check against Israeli candidate values.
        profile: 'existing' (existing building regulations: passages 90 cm) or
        'new' (ת"י 1918-1: accessible route 130 cm). Checks: passages between
        furniture, door block widths, and whether each room (closed polyline on a
        room layer) has a free 150 cm wheelchair turning circle. Results are a
        PRE-CHECK only: values must be verified and signed by a מורשה נגישות."""
        if profile not in ACCESS_PROFILES:
            raise ValueError(f"profile must be one of {list(ACCESS_PROFILES)}")
        P = ACCESS_PROFILES[profile]
        doc = _doc()
        cm = cm_per_unit(doc)
        res = check_layout(min_passage_cm=P["min_passage"], window=window,
                           furniture_layers=furniture_layers, wall_layers=wall_layers)
        sc = collect(doc, window, furniture_layers, wall_layers, None, room_layers)
        obstacles = [f["poly"] for f in sc["furniture"] if f["poly"]]
        rooms_out = []
        for rm in sc["rooms"]:
            area_u = G.poly_area(rm["poly"])
            if area_u * cm * cm < 20000:  # skip < 2 m²
                continue
            x, y, rad = G.largest_free_circle(rm["poly"], obstacles, sc["walls"], step=10 / cm)
            diam = 2 * rad * cm
            rooms_out.append({
                "room": room_name(rm, sc["texts"]) or rm["handle"],
                "handle": rm["handle"],
                "largest_free_circle_cm": round(diam),
                "turning_ok": diam >= P["turning_diameter"],
                "best_spot": [round(x, 1), round(y, 1)] if x is not None else None,
            })
        doors = []
        for d in sc["door_blocks"]:
            bb = G.poly_bbox(d["poly"]) if d["poly"] else d["bbox"]
            # a door symbol is ~leaf x leaf (with swing) or leaf x wall: leaf ~ larger side
            leaf = max(bb[2] - bb[0], bb[3] - bb[1]) * cm
            doors.append({"door": f"{d['name']} ({d['handle']})", "approx_width_cm": round(leaf),
                          "ok": leaf >= P["min_door"]})
        return {
            "profile": P["label"],
            "values_cm": {k: v for k, v in P.items() if k != "label"},
            "passages": {"tight": res["tight_passages"], "overlaps": res["overlaps"]},
            "rooms_turning_circle": rooms_out or "לא נמצאו חדרים - צייר קו סגור לכל חדר בשכבת ROOM/חדר או העבר room_layers",
            "doors_rough": doors[:50],
            "doors_note": "רוחב דלת מוערך מגודל הבלוק - יש לאמת רוחב מעבר נטו בפועל.",
            "not_checked": "שיפועים, מפלסים, ידיות, ניגודיות, גובה דלפקים, שירותי נכים - בדיקה ידנית.",
            "warning": VERIFY_NOTE,
        }

    @mcp.tool()
    @_retry
    def occupancy_and_exits(use: str = "office", room_layers: list[str] | None = None, area_m2: float | None = None) -> dict:
        """Rough egress estimate (candidate Israeli values): occupants from area by
        use ('office' 10 m²/p, 'restaurant' 1, 'retail_ground' 3, 'retail_upper' 6),
        and the minimum number of exits (2 from 50 persons, 3 above 500, 4 above
        1000). area_m2 defaults to the sum of room polygons. Verify with a fire
        safety consultant."""
        if use not in OCCUPANT_LOAD:
            raise ValueError(f"use must be one of {list(OCCUPANT_LOAD)}")
        doc = _doc()
        cm = cm_per_unit(doc)
        if area_m2 is None:
            sc = collect(doc, None, room_layers=room_layers)
            area_m2 = sum(G.poly_area(r["poly"]) for r in sc["rooms"]) * cm * cm / 10000
        persons = math.ceil(area_m2 / OCCUPANT_LOAD[use]) if area_m2 else 0
        exits = 1 if persons < 50 else 2 if persons <= 500 else 3 if persons <= 1000 else 4
        return {
            "area_m2": round(area_m2, 1), "use": use, "m2_per_person": OCCUPANT_LOAD[use],
            "estimated_persons": persons, "min_exits": exits,
            "door_notes": "מעל 50 איש: דלתות נפתחות לכיוון המילוט; מעל 100: ידית בהלה.",
            "warning": VERIFY_NOTE,
        }

    # ======================================================================
    # Rooms and areas
    # ======================================================================

    def _area_field(doc, ent, cm) -> str:
        oid = doc.Utility.GetObjectIdString(ent, False)
        factor = (cm / 100.0) ** 2  # drawing units² -> m²
        return "%<\\AcObjProp Object(%<\\_ObjId " + oid + ">%).Area \\f \"%lu2%pr2%ct8[" + repr(factor) + "]\">%"

    @mcp.tool()
    @_retry
    def list_rooms(room_layers: list[str] | None = None) -> list[dict]:
        """Rooms = closed polylines on room layers (ROOM/AREA/חדר/שטח, or given).
        Returns name (text found inside), area m², perimeter m, size, handle."""
        doc = _doc()
        cm = cm_per_unit(doc)
        sc = collect(doc, None, room_layers=room_layers)
        out = []
        for rm in sc["rooms"]:
            bb = G.poly_bbox(rm["poly"])
            per = sum(math.hypot(e[2] - e[0], e[3] - e[1]) for e in G.poly_edges(rm["poly"]))
            out.append({
                "handle": rm["handle"], "name": room_name(rm, sc["texts"]),
                "area_m2": round(G.poly_area(rm["poly"]) * cm * cm / 10000, 2),
                "perimeter_m": round(per * cm / 100, 2),
                "size_cm": [round((bb[2] - bb[0]) * cm), round((bb[3] - bb[1]) * cm)],
            })
        return sorted(out, key=lambda r: -r["area_m2"])

    @mcp.tool()
    @_retry
    def create_room(x: float, y: float, name: str, layer: str = "A-AREA", tag: bool = True) -> dict:
        """Create a room boundary by 'clicking' inside a room at (x, y) (AutoCAD
        BOUNDARY), put it on the room layer, and optionally tag it with the name
        and a LIVE area (m², updates when the boundary changes)."""
        doc = _doc()
        before = doc.ModelSpace.Count
        doc.Layers.Add(layer)
        doc.SendCommand(f"_.-BOUNDARY _A _O _P  _X {x},{y}\n\n")
        for _ in range(40):
            time.sleep(0.15)
            if doc.ModelSpace.Count > before:
                break
        if doc.ModelSpace.Count <= before:
            # older syntax fallback
            doc.SendCommand(f"_.-BOUNDARY {x},{y}\n\n")
            for _ in range(40):
                time.sleep(0.15)
                if doc.ModelSpace.Count > before:
                    break
        if doc.ModelSpace.Count <= before:
            raise RuntimeError("לא נוצר גבול - ודא שהנקודה בתוך חדר סגור.")
        ent = doc.ModelSpace.Item(doc.ModelSpace.Count - 1)
        ent.Layer = layer
        out = {"handle": ent.Handle, "area_m2": round(ent.Area * cm_per_unit(doc) ** 2 / 10000, 2)}
        if tag:
            out["tag"] = tag_room(ent.Handle, name)
        return out

    @mcp.tool()
    @_retry
    def tag_room(room_handle: str, name: str, text_height: float | None = None, layer: str = "A-AREA-IDEN") -> str:
        """Add a room tag (name + LIVE area in m²) at the room's center."""
        doc = _doc()
        cm = cm_per_unit(doc)
        ent = S._ent_by_handle(doc, room_handle)
        c = list(ent.Coordinates)
        poly = [(c[i], c[i + 1]) for i in range(0, len(c), 2)]
        cx, cy = G.poly_centroid(poly)
        h = text_height or (15 / cm)
        txt = f"{name}\\P{_area_field(doc, ent, cm)} מ\"ר"
        doc.Layers.Add(layer)
        m = _space(doc).AddMText(_pt(cx, cy), 0.0, txt)
        m.Height = h
        m.AttachmentPoint = 5  # middle center
        m.InsertionPoint = _pt(cx, cy)
        _apply_layer(m, layer)
        doc.Regen(1)
        return m.Handle

    @mcp.tool()
    @_retry
    def area_table(x: float, y: float, room_layers: list[str] | None = None, text_height: float | None = None) -> dict:
        """Draw an AutoCAD table of all rooms: name + LIVE area (m²) + total."""
        doc = _doc()
        cm = cm_per_unit(doc)
        sc = collect(doc, None, room_layers=room_layers)
        rooms = sc["rooms"]
        if not rooms:
            raise RuntimeError("לא נמצאו חדרים (קווים סגורים בשכבת חדרים).")
        h = text_height or (12 / cm)
        rows = len(rooms) + 3
        t = _space(doc).AddTable(_pt(x, y), rows, 2, h * 2.2, h * 18)
        t.SetText(0, 0, "טבלת שטחים")
        t.SetText(1, 0, "חלל")
        t.SetText(1, 1, 'שטח (מ"ר)')
        total = 0.0
        for i, rm in enumerate(rooms):
            ent = S._ent_by_handle(doc, rm["handle"])
            t.SetText(i + 2, 0, room_name(rm, sc["texts"]) or f"חלל {i + 1}")
            t.SetText(i + 2, 1, _area_field(doc, ent, cm))
            total += G.poly_area(rm["poly"]) * cm * cm / 10000
        t.SetText(rows - 1, 0, 'סה"כ')
        t.SetText(rows - 1, 1, f"{total:.2f}")
        try:
            for r in range(rows):
                for c in range(2):
                    t.SetCellTextHeight(r, c, h)
        except Exception:
            pass
        _apply_layer(t, None)
        doc.Regen(1)
        return {"table": t.Handle, "rooms": len(rooms), "total_m2": round(total, 2),
                "note": "סה\"כ הוא ערך קבוע לרגע היצירה; שטחי החדרים מתעדכנים לבד."}

    # ======================================================================
    # Blocks: attributes, dynamic properties, replace
    # ======================================================================

    @mcp.tool()
    @_retry
    def get_block_data(handle: str) -> dict:
        """Attributes (tag -> value) and dynamic properties of one block."""
        doc = _doc()
        ent = S._ent_by_handle(doc, handle)
        out = {"block": ent.EffectiveName, "attributes": {}, "dynamic": {}}
        if ent.HasAttributes:
            for a in ent.GetAttributes():
                out["attributes"][a.TagString] = a.TextString
        if ent.IsDynamicBlock:
            for p in ent.GetDynamicBlockProperties():
                if p.PropertyName.lower() == "origin":
                    continue
                try:
                    allowed = list(p.AllowedValues) if p.AllowedValues else None
                except Exception:
                    allowed = None
                out["dynamic"][p.PropertyName] = {"value": p.Value, "read_only": bool(p.ReadOnly), "allowed": allowed}
        return out

    @mcp.tool()
    @_retry
    def set_block_data(handles: list[str], attributes: dict | None = None, dynamic: dict | None = None) -> str:
        """Set attribute values (tag -> text) and/or dynamic properties
        (name -> value, e.g. {'Length': 180, 'Visibility1': 'שולחן 6'}) on blocks."""
        doc = _doc()
        n = 0
        for h in handles:
            ent = S._ent_by_handle(doc, h)
            if attributes and ent.HasAttributes:
                up = {k.upper(): v for k, v in attributes.items()}
                for a in ent.GetAttributes():
                    if a.TagString.upper() in up:
                        a.TextString = str(up[a.TagString.upper()])
            if dynamic and ent.IsDynamicBlock:
                for p in ent.GetDynamicBlockProperties():
                    if p.PropertyName in dynamic and not p.ReadOnly:
                        p.Value = dynamic[p.PropertyName]
            n += 1
        return f"עודכנו {n} בלוקים"

    @mcp.tool()
    @_retry
    def replace_block(old_block: str, new_name_or_path: str, window: list[float] | None = None,
                      keep_scale: bool = True) -> dict:
        """Replace every placement of block old_block (optionally only inside
        window) with another block (name in drawing or full .dwg path), keeping
        position, rotation, layer and (optionally) scale. E.g. swap chair model."""
        doc = _doc()
        targets = []
        for ent in doc.ModelSpace:
            if ent.ObjectName == "AcDbBlockReference" and ent.EffectiveName.lower() == old_block.lower():
                if window and not overlaps(_bbox(ent), window):
                    continue
                targets.append(ent)
        done = []
        for ent in targets:
            ip, rot, lay = ent.InsertionPoint, ent.Rotation, ent.Layer
            sx = ent.XScaleFactor if keep_scale else 1.0
            new = _space(doc).InsertBlock(_pt(ip[0], ip[1]), new_name_or_path, sx, sx, sx, rot)
            new.Layer = lay
            _apply_layer(new, None)
            ent.Delete()
            done.append(new.Handle)
        return {"replaced": len(done), "new_handles": done[:200]}

    # ======================================================================
    # FF&E schedule / quantities
    # ======================================================================

    def _read_prices(path: str) -> dict:
        prices = {}
        ext = os.path.splitext(path)[1].lower()
        rows = []
        if ext in (".xlsx", ".xlsm"):
            try:
                import openpyxl  # optional
            except ImportError as exc:
                raise RuntimeError("לקובץ Excel צריך openpyxl - שמור את המחירון כ-CSV") from exc
            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            ws = wb.active
            rows = [[("" if c is None else str(c)) for c in r] for r in ws.iter_rows(values_only=True)]
        else:
            for enc in ("utf-8-sig", "cp1255"):
                try:
                    with open(path, encoding=enc, newline="") as f:
                        rows = list(csv.reader(f))
                    break
                except UnicodeDecodeError:
                    continue
        if not rows:
            return prices
        head = [h.strip().lower() for h in rows[0]]

        def col(*names):
            for i, h in enumerate(head):
                if any(n in h for n in names):
                    return i
            return None

        ib = col("block", "בלוק", "name", "שם", "פריט", "item")
        ip_ = col("price", "מחיר")
        isup = col("supplier", "ספק")
        idesc = col("desc", "תיאור", "model", "דגם")
        if ib is None or ip_ is None:
            raise RuntimeError("במחירון חייבות להיות עמודות 'בלוק' ו'מחיר'")
        for r in rows[1:]:
            if len(r) <= max(ib, ip_) or not r[ib].strip():
                continue
            try:
                price = float(str(r[ip_]).replace(",", "").replace("₪", "").strip() or 0)
            except ValueError:
                price = 0.0
            prices[r[ib].strip().lower()] = {
                "price": price,
                "supplier": r[isup].strip() if isup is not None and len(r) > isup else "",
                "description": r[idesc].strip() if idesc is not None and len(r) > idesc else "",
            }
        return prices

    @mcp.tool()
    @_retry
    def furniture_schedule(
        group_by_room: bool = True,
        price_list_path: str | None = None,
        export_csv: bool = True,
        draw_table_at: list[float] | None = None,
        furniture_layers: list[str] | None = None,
        room_layers: list[str] | None = None,
        window: list[float] | None = None,
    ) -> dict:
        """FF&E / quantities schedule from the furniture blocks: count per block,
        optionally per room (rooms = closed polylines on room layers), block
        attributes (code, supplier, finish...), and prices from a price list
        (CSV/XLSX with columns בלוק/block + מחיר/price [+ ספק, תיאור]) with totals.
        export_csv writes an Excel-ready CSV next to the drawing (Hebrew OK).
        draw_table_at [x, y] also draws the schedule as an AutoCAD table."""
        doc = _doc()
        sc = collect(doc, window, furniture_layers, None, None, room_layers)
        prices = _read_prices(price_list_path) if price_list_path else {}
        rooms = [(room_name(r, sc["texts"]) or r["handle"], r["poly"]) for r in sc["rooms"]] if group_by_room else []
        groups: dict[tuple, dict] = {}
        for f in sc["furniture"] + sc["lights"]:
            if f["proposal"] or not f["poly"]:
                continue
            ent = S._ent_by_handle(doc, f["handle"])
            attrs = {}
            try:
                if ent.HasAttributes:
                    attrs = {a.TagString: a.TextString for a in ent.GetAttributes()}
            except Exception:
                pass
            room = ""
            if rooms:
                cx, cy = G.poly_centroid(f["poly"])
                for rn, rp in rooms:
                    if G.point_in_poly(cx, cy, rp):
                        room = rn
                        break
            key = (room, f["name"], json.dumps(attrs, ensure_ascii=False, sort_keys=True))
            g = groups.setdefault(key, {"room": room, "block": f["name"], "attributes": attrs, "qty": 0})
            g["qty"] += 1
        items = []
        total = 0.0
        missing = set()
        for g in sorted(groups.values(), key=lambda g: (g["room"], g["block"])):
            p = prices.get(g["block"].lower())
            if prices and not p:
                missing.add(g["block"])
            unit = p["price"] if p else None
            line = round(unit * g["qty"], 2) if unit is not None else None
            total += line or 0
            items.append({**g, "supplier": p["supplier"] if p else "", "description": p["description"] if p else "",
                          "unit_price": unit, "line_total": line})
        out: dict[str, Any] = {"lines": items, "total_items": sum(i["qty"] for i in items)}
        if prices:
            out["total_price"] = round(total, 2)
            out["blocks_without_price"] = sorted(missing)
        if export_csv:
            base = os.path.splitext(doc.FullName or os.path.join(os.path.expanduser("~"), "Documents", doc.Name))[0]
            path = f"{base}_כתב_כמויות_{dt.datetime.now():%Y%m%d-%H%M}.csv"
            attr_keys = sorted({k for i in items for k in i["attributes"]})
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["חדר", "פריט (בלוק)", "תיאור", "ספק", *attr_keys, "כמות", "מחיר יחידה", 'סה"כ'])
                for i in items:
                    w.writerow([i["room"], i["block"], i["description"], i["supplier"],
                                *[i["attributes"].get(k, "") for k in attr_keys],
                                i["qty"], i["unit_price"] if i["unit_price"] is not None else "",
                                i["line_total"] if i["line_total"] is not None else ""])
                if prices:
                    w.writerow(["", 'סה"כ', "", "", *["" for _ in attr_keys], out["total_items"], "", out["total_price"]])
            out["csv"] = path
        if draw_table_at:
            h = 12 / cm_per_unit(doc)
            cols = ["חדר", "פריט", "כמות"] + (["מחיר", 'סה"כ'] if prices else [])
            t = _space(doc).AddTable(_pt(draw_table_at[0], draw_table_at[1]), len(items) + 2, len(cols), h * 2.2, h * 14)
            t.SetText(0, 0, "כתב כמויות ריהוט")
            for c, name in enumerate(cols):
                t.SetText(1, c, name)
            for r, i in enumerate(items, start=2):
                vals = [i["room"], i["block"], str(i["qty"])]
                if prices:
                    vals += ["" if i["unit_price"] is None else f"{i['unit_price']:,.0f}",
                             "" if i["line_total"] is None else f"{i['line_total']:,.0f}"]
                for c, v in enumerate(vals):
                    t.SetText(r, c, v)
            _apply_layer(t, None)
            out["table"] = t.Handle
        return out

    # ======================================================================
    # Placement helpers (Claude decides intent, these place exactly)
    # ======================================================================

    @mcp.tool()
    @_retry
    def place_along_line(
        block: str, x1: float, y1: float, x2: float, y2: float,
        count: int | None = None, spacing: float | None = None, offset: float = 0.0,
        side: str = "left", margin: float = 0.0, layer: str | None = None, scale: float = 1.0,
    ) -> dict:
        """Place copies of a block along a line (typically a wall face), rotated
        to follow it. Give count (evenly spread) or spacing (centre to centre).
        offset = distance from the line towards `side` ('left' or 'right' of
        direction p1->p2); margin = free length kept at both ends. Units: drawing
        units. Block insertion points are assumed at the item's back-centre or
        corner - check with view_drawing and adjust offset if needed."""
        L = math.hypot(x2 - x1, y2 - y1)
        if L == 0:
            raise ValueError("Zero-length line")
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        nx, ny = (-uy, ux) if side == "left" else (uy, -ux)
        usable = L - 2 * margin
        if count:
            positions = [margin + usable * (i + 0.5) / count for i in range(count)]
        elif spacing:
            n = int(usable // spacing) + 1
            start = margin + (usable - (n - 1) * spacing) / 2
            positions = [start + i * spacing for i in range(n)]
        else:
            raise ValueError("Give count or spacing")
        rot = math.atan2(uy, ux) + (0 if side == "left" else math.pi)
        doc = _doc()
        handles = []
        for t in positions:
            px, py = x1 + ux * t + nx * offset, y1 + uy * t + ny * offset
            e = _space(doc).InsertBlock(_pt(px, py), block, scale, scale, scale, rot)
            _apply_layer(e, layer)
            handles.append(e.Handle)
        return {"placed": len(handles), "handles": handles, "rotation_deg": round(math.degrees(rot), 1)}

    @mcp.tool()
    @_retry
    def place_grid(block: str, x: float, y: float, rows: int, cols: int, dx: float, dy: float,
                   rotation_deg: float = 0.0, layer: str | None = None, scale: float = 1.0) -> dict:
        """Place a block in a rows x cols grid starting at (x, y) with spacing
        dx, dy (e.g. desks in an open space, tables in a restaurant)."""
        doc = _doc()
        a = math.radians(rotation_deg)
        handles = []
        for r in range(rows):
            for c in range(cols):
                e = _space(doc).InsertBlock(_pt(x + c * dx, y + r * dy), block, scale, scale, scale, a)
                _apply_layer(e, layer)
                handles.append(e.Handle)
        return {"placed": len(handles), "handles": handles}

    @mcp.tool()
    @_retry
    def lighting_grid(room_handle: str, block: str, spacing_cm: float = 150, margin_cm: float = 60,
                      layer: str = "E-LITE") -> dict:
        """Place light fixtures (a block) on a centred grid inside a room polygon,
        spacing_cm apart and at least margin_cm from the room edges. For
        reflected ceiling / lighting plans; count appears in furniture_schedule
        if the layer is included."""
        doc = _doc()
        cm = cm_per_unit(doc)
        ent = S._ent_by_handle(doc, room_handle)
        c = list(ent.Coordinates)
        poly = [(c[i], c[i + 1]) for i in range(0, len(c), 2)]
        pts = G.grid_points_in_poly(poly, spacing_cm / cm, spacing_cm / cm, margin_cm / cm)
        doc.Layers.Add(layer)
        handles = []
        for x, y in pts:
            e = _space(doc).InsertBlock(_pt(x, y), block, 1.0, 1.0, 1.0, 0.0)
            _apply_layer(e, layer)
            handles.append(e.Handle)
        return {"placed": len(handles), "handles": handles}

    # ======================================================================
    # Compare revisions / other drawings (without opening them)
    # ======================================================================

    def _read_blocks_dbx(path: str):
        acad = _acad()
        dbx = None
        for prog in ("ObjectDBX.AxDbDocument.24", "ObjectDBX.AxDbDocument.23", "ObjectDBX.AxDbDocument"):
            try:
                dbx = acad.GetInterfaceObject(prog)
                break
            except Exception:
                continue
        if dbx is None:
            raise RuntimeError("ObjectDBX לא זמין")
        dbx.Open(path)
        items = []
        for e in dbx.ModelSpace:
            if e.ObjectName == "AcDbBlockReference":
                ip = e.InsertionPoint
                try:
                    name = e.EffectiveName
                except Exception:
                    name = e.Name
                items.append((name, ip[0], ip[1], round(math.degrees(e.Rotation), 1)))
        return items

    def _current_blocks(doc):
        items = []
        for e in doc.ModelSpace:
            if e.ObjectName == "AcDbBlockReference" and not e.Layer.upper().startswith(PREFIX):
                ip = e.InsertionPoint
                items.append((e.EffectiveName, ip[0], ip[1], round(math.degrees(e.Rotation), 1)))
        return items

    @mcp.tool()
    @_retry
    def compare_with_drawing(other_dwg_path: str, tolerance_cm: float = 2.0) -> dict:
        """Compare the furniture/blocks of the open drawing with another DWG
        (e.g. the previous revision) WITHOUT opening it: what was added, removed,
        moved or rotated. Good for 'what changed since the version the client
        approved'. For full line-by-line comparison use AutoCAD's DWG Compare."""
        doc = _doc()
        tol = tolerance_cm / cm_per_unit(doc)
        old = _read_blocks_dbx(other_dwg_path)
        new = _current_blocks(doc)
        used = [False] * len(old)
        moved, added = [], []
        for nm, x, y, r in new:
            best, bi = None, -1
            for i, (on, ox, oy, orot) in enumerate(old):
                if used[i] or on != nm:
                    continue
                d = math.hypot(x - ox, y - oy)
                if best is None or d < best:
                    best, bi = d, i
            if bi >= 0 and best is not None and best <= tol and abs(old[bi][3] - r) < 0.5:
                used[bi] = True
            elif bi >= 0 and best is not None and best < tol * 200:
                used[bi] = True
                moved.append({"block": nm, "from": [round(old[bi][1], 1), round(old[bi][2], 1)],
                              "to": [round(x, 1), round(y, 1)], "rotation": [old[bi][3], r]})
            else:
                added.append({"block": nm, "at": [round(x, 1), round(y, 1)]})
        removed = [{"block": on, "at": [round(ox, 1), round(oy, 1)]} for i, (on, ox, oy, _) in enumerate(old) if not used[i]]

        def summary(lst):
            s: dict[str, int] = {}
            for i in lst:
                s[i["block"]] = s.get(i["block"], 0) + 1
            return s

        return {"added": summary(added), "removed": summary(removed), "moved_or_rotated": len(moved),
                "details": {"added": added[:100], "removed": removed[:100], "moved": moved[:100]}}

    # ======================================================================
    # Pre-send check, sheets
    # ======================================================================

    @mcp.tool()
    @_retry
    def presend_check(run_layout_check: bool = True) -> dict:
        """Check the drawing before sending to a client / contractor: leftover
        Claude proposals, missing xrefs and images, objects on layer 0, empty
        layers, unsaved changes, plus a layout check. Changes nothing."""
        doc = _doc()
        issues: list[str] = []
        props = [l.Name for l in doc.Layers if l.Name.upper().startswith(PREFIX)]
        if props:
            issues.append(f"נשארו שכבות הצעה של Claude: {', '.join(props)} - לאשר או לדחות לפני שליחה")
        folder = os.path.dirname(doc.FullName or "")
        for b in doc.Blocks:
            try:
                if b.IsXRef:
                    p = b.Path
                    full = p if os.path.isabs(p) else os.path.join(folder, p)
                    if not os.path.exists(full):
                        issues.append(f"רפרנס חסר: {b.Name} ({p})")
            except Exception:
                continue
        layer0, counts = 0, {}
        for e in doc.ModelSpace:
            counts[e.Layer] = counts.get(e.Layer, 0) + 1
            if e.Layer == "0":
                layer0 += 1
            if e.ObjectName == "AcDbRasterImage":
                try:
                    p = e.ImageFile
                    if p and not os.path.exists(p if os.path.isabs(p) else os.path.join(folder, p)):
                        issues.append(f"תמונה חסרה: {p}")
                except Exception:
                    pass
        if layer0:
            issues.append(f"{layer0} אלמנטים בשכבה 0")
        empty = [l.Name for l in doc.Layers if counts.get(l.Name, 0) == 0 and l.Name not in ("0", "Defpoints")]
        if not doc.Saved:
            issues.append("יש שינויים שלא נשמרו")
        out: dict[str, Any] = {"issues": issues, "empty_layers": empty[:50],
                               "tip": "ניקוי שכבות/בלוקים ריקים: PURGE ב-AutoCAD (או בקש ממני)."}
        if run_layout_check:
            lc = check_layout()
            out["layout"] = {k: lc[k] for k in ("ok", "overlaps", "tight_passages", "wall_hits", "door_swing_blocked")}
        out["ready"] = not issues and (not run_layout_check or out["layout"]["ok"])
        return out

    @mcp.tool()
    @_retry
    def purge_drawing() -> str:
        """Remove unused layers, blocks and styles (AutoCAD PURGE ALL). Ask the
        user first - it cannot be reversed after saving."""
        doc = _doc()
        doc.PurgeAll()
        return "בוצע ניקוי (Purge)"

    @mcp.tool()
    @_retry
    def export_sheets_pdf(output_folder: str | None = None, layouts: list[str] | None = None) -> dict:
        """Export every sheet (paper-space layout, or the listed ones) to PDF
        using each sheet's own page setup, one PDF per sheet, into a folder next
        to the drawing. Page setups are not changed."""
        doc = _doc()
        base = os.path.splitext(doc.FullName or os.path.join(os.path.expanduser("~"), "Documents", doc.Name))[0]
        folder = output_folder or f"{base}_PDF_{dt.datetime.now():%Y%m%d-%H%M}"
        os.makedirs(folder, exist_ok=True)
        prev = doc.ActiveLayout
        prev_bg = doc.GetVariable("BACKGROUNDPLOT")
        doc.SetVariable("BACKGROUNDPLOT", 0)
        done, failed = [], []
        try:
            lays = sorted([l for l in doc.Layouts if l.Name != "Model"], key=lambda l: l.TabOrder)
            for lay in lays:
                if layouts and lay.Name not in layouts:
                    continue
                doc.ActiveLayout = lay
                path = os.path.join(folder, f"{lay.TabOrder:02d}_{lay.Name}.pdf")
                ok = doc.Plot.PlotToFile(path, "DWG To PDF.pc3")
                (done if ok else failed).append(lay.Name)
        finally:
            doc.ActiveLayout = prev
            doc.SetVariable("BACKGROUNDPLOT", prev_bg)
        return {"folder": folder, "exported": done, "failed": failed}

    # ======================================================================
    # Numbered view + 3D viewer
    # ======================================================================

    @mcp.tool()
    @_retry
    def view_numbered(window: list[float] | None = None, max_size: int = 1600):
        """Picture of the plan where every furniture item has a NUMBER, plus a
        legend number -> block + handle. Use it so the user and Claude talk about the
        same item ('move 7 to the left'). Proposal items are magenta, walls black,
        doors green."""
        from PIL import Image as PILImage, ImageDraw
        from mcp.server.fastmcp import Image as MImage
        import io

        doc = _doc()
        sc = collect(doc, window)
        polys = [f["poly"] for f in sc["furniture"] if f["poly"]] + [r["poly"] for r in sc["rooms"]]
        pts = [p for poly in polys for p in poly] + [(s[0], s[1]) for s in sc["walls"]] + [(s[2], s[3]) for s in sc["walls"]]
        if not pts:
            raise RuntimeError("אין מה להציג באזור הזה")
        if window:
            x1, y1, x2, y2 = min(window[0], window[2]), min(window[1], window[3]), max(window[0], window[2]), max(window[1], window[3])
        else:
            x1, y1 = min(p[0] for p in pts), min(p[1] for p in pts)
            x2, y2 = max(p[0] for p in pts), max(p[1] for p in pts)
        w, h = max(x2 - x1, 1e-6), max(y2 - y1, 1e-6)
        k = (max_size - 60) / max(w, h)
        W, H = int(w * k) + 60, int(h * k) + 60
        img = PILImage.new("RGB", (W, H), "white")
        d = ImageDraw.Draw(img)

        def T(x, y):
            return (30 + (x - x1) * k, H - 30 - (y - y1) * k)

        for rm in sc["rooms"]:
            d.polygon([T(*p) for p in rm["poly"]], outline=(170, 170, 170), fill=(246, 246, 246))
        for s in sc["walls"]:
            d.line([T(s[0], s[1]), T(s[2], s[3])], fill=(0, 0, 0), width=3)
        for dr in sc["door_arcs"]:
            c, r = dr["c"], dr["r"]
            box = [T(c[0] - r, c[1] + r), T(c[0] + r, c[1] - r)]
            d.arc([box[0][0], box[0][1], box[1][0], box[1][1]], -dr["a1"], -dr["a0"], fill=(0, 150, 0), width=2)
        for db in sc["door_blocks"]:
            if db["poly"]:
                d.polygon([T(*p) for p in db["poly"]], outline=(0, 150, 0))
        for l in sc["lights"]:
            if l["poly"]:
                lx, ly = T(*G.poly_centroid(l["poly"]))
                d.ellipse([lx - 4, ly - 4, lx + 4, ly + 4], outline=(200, 150, 0), fill=(255, 225, 120))
        legend = []
        for i, f in enumerate([f for f in sc["furniture"] if f["poly"]], start=1):
            col = (200, 0, 200) if f["proposal"] else (20, 90, 200)
            d.polygon([T(*p) for p in f["poly"]], outline=col)
            cx, cy = T(*G.poly_centroid(f["poly"]))
            r = 9
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
            d.text((cx - (6 if i < 10 else 9), cy - 6), str(i), fill="white")
            legend.append(f"{i}: {f['name']} [{f['handle']}]" + (" (הצעה)" if f["proposal"] else ""))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return ["\n".join(legend) or "אין רהיטים", MImage(data=buf.getvalue(), format="png")]

    @mcp.tool()
    @_retry
    def export_3d_view(
        output_path: str | None = None, wall_height_cm: float = 270, title: str | None = None,
        window: list[float] | None = None, wall_layers: list[str] | None = None,
        furniture_layers: list[str] | None = None, room_layers: list[str] | None = None,
    ) -> dict:
        """Turn the 2D plan into an interactive 3D model in one HTML file that
        opens in any browser / phone: walls raised to wall_height_cm, furniture
        as boxes with typical heights by type (sofa, table, cabinet...), floors
        per room with names, doors as openings colour, proposal items in magenta
        with an on/off switch. For showing clients a quick volumetric view - not
        a render. Saved next to the drawing unless output_path is given."""
        doc = _doc()
        cm = cm_per_unit(doc)
        sc = collect(doc, window, furniture_layers, wall_layers, None, room_layers)
        m = cm / 100.0  # drawing units -> meters
        pts = [p for f in sc["furniture"] if f["poly"] for p in f["poly"]] + \
              [(s[0], s[1]) for s in sc["walls"]] + [p for r in sc["rooms"] for p in r["poly"]]
        if not pts:
            raise RuntimeError("לא נמצאו קירות/רהיטים/חדרים להצגה")
        ox, oy = min(p[0] for p in pts), min(p[1] for p in pts)
        cx = (max(p[0] for p in pts) - ox) * m / 2
        cy = (max(p[1] for p in pts) - oy) * m / 2

        def P(x, y):
            return [round((x - ox) * m - cx, 3), round((y - oy) * m - cy, 3)]

        data = {
            "walls": [P(s[0], s[1]) + P(s[2], s[3]) for s in sc["walls"]],
            "wallH": wall_height_cm / 100,
            "rooms": [{"name": room_name(r, sc["texts"]), "poly": [P(*p) for p in r["poly"]]} for r in sc["rooms"]],
            "items": [{"name": f["name"], "poly": [P(*p) for p in f["poly"]], "h": _height_for(f["name"]) / 100,
                       "proposal": f["proposal"]} for f in sc["furniture"] if f["poly"]],
            "doors": [{"poly": [P(*p) for p in d["poly"]]} for d in sc["door_blocks"] if d["poly"]],
            "windows": [{"poly": [P(*p) for p in w["poly"]]} for w in sc["windows"] if w["poly"]],
            "lights": [P(*G.poly_centroid(l["poly"])) for l in sc["lights"] if l["poly"]],
        }
        if not data["rooms"] and not data["walls"]:
            raise RuntimeError("לא נמצאו קירות - העבר wall_layers")
        name = title or os.path.splitext(doc.Name)[0]
        out = output_path or (os.path.splitext(doc.FullName or os.path.join(os.path.expanduser("~"), "Documents", doc.Name))[0] + "_3D.html")
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(_viewer_html(name, data))
        return {"html": out, "walls": len(data["walls"]), "items": len(data["items"]), "rooms": len(data["rooms"]),
                "note": "לפתוח בדפדפן. אפשר לשלוח ללקוח כקובץ או לפרסם כקישור."}


def _viewer_html(title: str, data: dict) -> str:
    t = html.escape(title)
    js = json.dumps(data, ensure_ascii=False)
    return """<!DOCTYPE html>
<html lang="he" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__T__ - תלת מימד</title>
<style>
html,body{margin:0;height:100%;overflow:hidden;background:#f3f1ed;font-family:Arial,Helvetica,sans-serif}
#bar{position:fixed;top:12px;right:12px;left:12px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;z-index:2}
#bar h1{font-size:16px;margin:0 0 0 auto;color:#333;background:#fff;padding:6px 12px;border-radius:8px;box-shadow:0 1px 4px rgba(0,0,0,.1)}
button{font:inherit;font-size:13px;border:0;background:#fff;padding:7px 12px;border-radius:8px;box-shadow:0 1px 4px rgba(0,0,0,.12);cursor:pointer}
button.on{background:#333;color:#fff}
#tip{position:fixed;pointer-events:none;background:#222;color:#fff;font-size:12px;padding:4px 8px;border-radius:6px;display:none;z-index:3}
.lbl{direction:rtl;font-size:13px;font-weight:bold;color:#555;background:rgba(255,255,255,.85);padding:2px 6px;border-radius:5px;white-space:nowrap}
#foot{position:fixed;bottom:10px;right:12px;font-size:11px;color:#888}
</style></head><body>
<div id="bar"><h1>__T__</h1>
<button id="b3d" class="on">תלת מימד</button><button id="btop">מבט על</button>
<button id="bwalls" class="on">קירות</button><button id="bfull">קירות מלאים</button><button id="bprop" class="on">הצעה</button><button id="blbl" class="on">שמות חדרים</button><button id="blit">תאורה</button></div>
<div id="tip"></div><div id="foot">גבהים משוערים לפי סוג פריט · לא הדמיה</div>
<script type="importmap">{"imports":{"three":"https://cdn.jsdelivr.net/npm/three@0.160.0/build/three.module.js","three/addons/":"https://cdn.jsdelivr.net/npm/three@0.160.0/examples/jsm/"}}</script>
<script type="module">
import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import {CSS2DRenderer, CSS2DObject} from 'three/addons/renderers/CSS2DRenderer.js';
const D = __DATA__;
const scene = new THREE.Scene(); scene.background = new THREE.Color(0xf3f1ed);
const cam = new THREE.PerspectiveCamera(45, innerWidth/innerHeight, 0.05, 2000);
const ren = new THREE.WebGLRenderer({antialias:true}); ren.setPixelRatio(devicePixelRatio); ren.setSize(innerWidth, innerHeight);
ren.shadowMap.enabled = true; document.body.appendChild(ren.domElement);
const lr = new CSS2DRenderer(); lr.setSize(innerWidth, innerHeight); Object.assign(lr.domElement.style,{position:'fixed',top:0,left:0,direction:'ltr',pointerEvents:'none'}); document.body.appendChild(lr.domElement);
scene.add(new THREE.HemisphereLight(0xffffff, 0xb8b2a8, 1.1));
const sun = new THREE.DirectionalLight(0xffffff, 1.4); sun.position.set(15, 30, 10); sun.castShadow = true;
sun.shadow.mapSize.set(2048,2048); Object.assign(sun.shadow.camera,{left:-40,right:40,top:40,bottom:-40}); scene.add(sun);
// plan Y -> scene -Z
const V = (p, y=0) => new THREE.Vector3(p[0], y, -p[1]);
function shapeOf(poly){ const s = new THREE.Shape(); poly.forEach((p,i)=> i? s.lineTo(p[0],p[1]) : s.moveTo(p[0],p[1])); return s; }
function prism(poly, h, mat, y0=0){ const g = new THREE.ExtrudeGeometry(shapeOf(poly), {depth:h, bevelEnabled:false});
  g.rotateX(-Math.PI/2); g.translate(0, y0, 0); const m = new THREE.Mesh(g, mat); m.castShadow = m.receiveShadow = true; return m; }
let minx=1e9,maxx=-1e9,miny=1e9,maxy=-1e9; const ext=p=>{minx=Math.min(minx,p[0]);maxx=Math.max(maxx,p[0]);miny=Math.min(miny,p[1]);maxy=Math.max(maxy,p[1]);};
D.walls.forEach(w=>{ext([w[0],w[1]]);ext([w[2],w[3]]);}); D.rooms.forEach(r=>r.poly.forEach(ext)); D.items.forEach(i=>i.poly.forEach(ext));
const size = Math.max(maxx-minx, maxy-miny, 5);
const ground = new THREE.Mesh(new THREE.PlaneGeometry(size*3, size*3), new THREE.MeshStandardMaterial({color:0xe9e5de}));
ground.rotation.x = -Math.PI/2; ground.position.y = -0.01; ground.receiveShadow = true; scene.add(ground);
const floorMats = [0xf7f3ec,0xf1ece4,0xf4efe8,0xeee9e1].map(c=>new THREE.MeshStandardMaterial({color:c}));
const labels = [];
D.rooms.forEach((r,i)=>{ scene.add(prism(r.poly, 0.02, floorMats[i%4]));
  if(r.name){ const el=document.createElement('div'); el.className='lbl'; el.textContent=r.name; const o=new CSS2DObject(el);
    const c=r.poly.reduce((a,p)=>[a[0]+p[0]/r.poly.length,a[1]+p[1]/r.poly.length],[0,0]); o.position.copy(V(c,0.05)); scene.add(o); labels.push(o);} });
const wallMat = new THREE.MeshStandardMaterial({color:0xffffff, roughness:.95});
const walls = new THREE.Group(); const T = 0.1;
D.walls.forEach(w=>{ const dx=w[2]-w[0], dy=w[3]-w[1], L=Math.hypot(dx,dy); if(L<0.02) return;
  const g=new THREE.BoxGeometry(L, D.wallH, T); const m=new THREE.Mesh(g, wallMat); m.castShadow=m.receiveShadow=true;
  m.position.set((w[0]+w[2])/2, D.wallH/2, -(w[1]+w[3])/2); m.rotation.y = Math.atan2(dy, dx); walls.add(m); });
scene.add(walls); const CUT = Math.min(1.2, D.wallH)/D.wallH; walls.scale.y = CUT;
const doorMat = new THREE.MeshStandardMaterial({color:0x7fb77e, transparent:true, opacity:.55});
D.doors.forEach(d=>scene.add(prism(d.poly, 0.03, doorMat)));
const winMat = new THREE.MeshStandardMaterial({color:0x9cc7e6, transparent:true, opacity:.5});
D.windows.forEach(d=>scene.add(prism(d.poly, 1.2, winMat, 0.9)));
const palette = [0x8a9bb0,0xb59b7f,0x9fb08a,0xc2a5a0,0x8fa9a6,0xb3a46e,0xa093b5];
const colorOf = n => { let h=0; for(const ch of n) h=(h*31+ch.charCodeAt(0))>>>0; return palette[h%palette.length]; };
const lightMat = new THREE.MeshStandardMaterial({color:0xfff2b0, emissive:0xffe680, emissiveIntensity:.8});
const lights = new THREE.Group(); (D.lights||[]).forEach(p=>{ const m=new THREE.Mesh(new THREE.CylinderGeometry(.09,.09,.03,20), lightMat); m.position.copy(V(p, D.wallH-0.02)); lights.add(m); }); scene.add(lights); lights.visible=false;
const items = [], prop = new THREE.Group(); const propMat = new THREE.MeshStandardMaterial({color:0xd03fd0, transparent:true, opacity:.85});
D.items.forEach(it=>{ const m = prism(it.poly, it.h, it.proposal? propMat : new THREE.MeshStandardMaterial({color:colorOf(it.name), roughness:.7}));
  m.userData.name = it.name + (it.proposal? ' (הצעה)':''); (it.proposal? prop : scene).add(m); items.push(m); });
scene.add(prop);
const ctl = new OrbitControls(cam, ren.domElement); ctl.enableDamping = true; ctl.maxPolarAngle = Math.PI/2.05;
function view3d(){ cam.position.set(size*0.55, size*1.15, size*0.95); ctl.target.set(0,0,0); ctl.update(); }
function viewTop(){ cam.position.set(0, size*1.4, 0.001); ctl.target.set(0,0,0); ctl.update(); }
view3d();
const tog=(id,f)=>{const b=document.getElementById(id); b.onclick=()=>{b.classList.toggle('on'); f(b.classList.contains('on'));};};
document.getElementById('b3d').onclick=()=>{view3d(); b3d.classList.add('on'); btop.classList.remove('on');};
document.getElementById('btop').onclick=()=>{viewTop(); btop.classList.add('on'); b3d.classList.remove('on');};
tog('bwalls', on=>walls.visible=on); tog('bfull', on=>walls.scale.y = on? 1 : CUT); tog('bprop', on=>prop.visible=on); tog('blbl', on=>labels.forEach(l=>l.visible=on)); tog('blit', on=>lights.visible=on);
const ray = new THREE.Raycaster(), mouse = new THREE.Vector2(), tip = document.getElementById('tip');
addEventListener('pointermove', e=>{ mouse.set(e.clientX/innerWidth*2-1, -e.clientY/innerHeight*2+1); ray.setFromCamera(mouse, cam);
  const hit = ray.intersectObjects(items.filter(m=>m.parent.visible))[0];
  if(hit){ tip.style.display='block'; tip.textContent=hit.object.userData.name; tip.style.left=(e.clientX+12)+'px'; tip.style.top=(e.clientY+12)+'px'; } else tip.style.display='none'; });
addEventListener('resize', ()=>{ cam.aspect=innerWidth/innerHeight; cam.updateProjectionMatrix(); ren.setSize(innerWidth,innerHeight); lr.setSize(innerWidth,innerHeight); });
(function loop(){ requestAnimationFrame(loop); ctl.update(); ren.render(scene, cam); lr.render(scene, cam); })();
</script></body></html>""".replace("__T__", t).replace("__DATA__", js)
