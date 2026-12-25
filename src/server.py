"""
AutoCAD MCP server for interior designers and architects, version 2.0.

Connects Claude (Claude Desktop) to the AutoCAD instance that is open on this
computer, through AutoCAD's COM (ActiveX) API. Works with full AutoCAD
(2021 and up), not AutoCAD LT.

All coordinates and sizes are in DRAWING UNITS (check get_drawing_info ->
units before drawing). Angles are in DEGREES.
"""

from __future__ import annotations

import datetime as _dt
import functools
import math
import os
import shutil
import time
from typing import Any

from mcp.server.fastmcp import FastMCP

import product

VERSION = "2.0"
mcp = FastMCP(product.NAME, instructions=product.INSTRUCTIONS)

# ---------------------------------------------------------------------------
# COM helpers
# ---------------------------------------------------------------------------

_INSUNITS = {
    0: "unitless", 1: "inches", 2: "feet", 4: "millimeters", 5: "centimeters",
    6: "meters", 14: "decimeters",
}

# AutoCAD COM error when it is busy (a command running, a dialog open).
_RPC_E_CALL_REJECTED = -2147418111
_BUSY_HINT = (
    "AutoCAD is busy. Press Esc in AutoCAD (close any open command or dialog) "
    "and try again."
)


def _com():
    import pythoncom  # noqa: WPS433 (Windows only)
    import win32com.client  # noqa: WPS433

    pythoncom.CoInitialize()
    return pythoncom, win32com.client


def _acad():
    pythoncom, client = _com()
    try:
        return client.GetActiveObject("AutoCAD.Application")
    except Exception as exc:  # pragma: no cover - Windows only
        raise RuntimeError(
            "AutoCAD is not running. Open AutoCAD with the drawing first."
        ) from exc


def _doc():
    acad = _acad()
    if acad.Documents.Count == 0:
        raise RuntimeError("No drawing is open in AutoCAD.")
    return acad.ActiveDocument


def _pt(x: float, y: float, z: float = 0.0):
    pythoncom, client = _com()
    return client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(x), float(y), float(z)))


def _pts2d(points: list[list[float]]):
    pythoncom, client = _com()
    flat: list[float] = []
    for p in points:
        flat.extend([float(p[0]), float(p[1])])
    return client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, tuple(flat))


def _rad(deg: float) -> float:
    return math.radians(float(deg))


def _retry(fn):
    """Retry COM calls that AutoCAD rejects while busy."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        last = None
        for attempt in range(6):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # pragma: no cover - Windows only
                code = getattr(exc, "hresult", None) or (exc.args[0] if exc.args else None)
                if code == _RPC_E_CALL_REJECTED:
                    last = exc
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise
        raise RuntimeError(_BUSY_HINT) from last

    return wrapper


def _space(doc):
    # 1 = acModelSpace
    return doc.ModelSpace if doc.ActiveSpace == 1 else doc.PaperSpace


def _ent_by_handle(doc, handle: str):
    try:
        return doc.HandleToObject(handle)
    except Exception as exc:
        raise RuntimeError(f"No entity with handle {handle}") from exc


def _bbox(ent):
    try:
        lo, hi = ent.GetBoundingBox()
        return [round(lo[0], 3), round(lo[1], 3), round(hi[0], 3), round(hi[1], 3)]
    except Exception:
        return None


def _describe(ent) -> dict[str, Any]:
    name = ent.ObjectName
    d: dict[str, Any] = {"handle": ent.Handle, "type": name, "layer": ent.Layer}
    try:
        if name == "AcDbBlockReference":
            d["block"] = ent.EffectiveName
            ip = ent.InsertionPoint
            d["insertion"] = [round(ip[0], 3), round(ip[1], 3)]
            d["rotation_deg"] = round(math.degrees(ent.Rotation), 2)
            d["scale"] = [round(ent.XScaleFactor, 4), round(ent.YScaleFactor, 4)]
        elif name == "AcDbLine":
            s, e = ent.StartPoint, ent.EndPoint
            d["start"] = [round(s[0], 3), round(s[1], 3)]
            d["end"] = [round(e[0], 3), round(e[1], 3)]
            d["length"] = round(ent.Length, 3)
        elif name in ("AcDbPolyline", "AcDb2dPolyline"):
            c = list(ent.Coordinates)
            step = 2 if name == "AcDbPolyline" else 3
            verts = [[round(c[i], 3), round(c[i + 1], 3)] for i in range(0, len(c), step)]
            d["closed"] = bool(ent.Closed)
            d["vertices"] = verts[:50]
            if len(verts) > 50:
                d["vertices_truncated"] = len(verts)
            d["length"] = round(ent.Length, 3)
            if ent.Closed:
                d["area"] = round(ent.Area, 3)
        elif name == "AcDbCircle":
            c = ent.Center
            d["center"] = [round(c[0], 3), round(c[1], 3)]
            d["radius"] = round(ent.Radius, 3)
        elif name == "AcDbArc":
            c = ent.Center
            d["center"] = [round(c[0], 3), round(c[1], 3)]
            d["radius"] = round(ent.Radius, 3)
            d["start_deg"] = round(math.degrees(ent.StartAngle), 2)
            d["end_deg"] = round(math.degrees(ent.EndAngle), 2)
        elif name in ("AcDbText", "AcDbMText"):
            d["text"] = ent.TextString[:300]
            ip = ent.InsertionPoint
            d["insertion"] = [round(ip[0], 3), round(ip[1], 3)]
            d["height"] = round(ent.Height, 3)
            try:
                d["style"] = ent.StyleName
            except Exception:
                pass
            if name == "AcDbText":
                try:
                    d["backward"] = bool(ent.Backward)
                except Exception:
                    pass
        elif "Dimension" in name:
            d["measurement"] = round(ent.Measurement, 3)
        elif name == "AcDbHatch":
            d["pattern"] = ent.PatternName
            d["area"] = round(ent.Area, 3)
    except Exception:
        pass
    bb = _bbox(ent)
    if bb:
        d["bbox"] = bb
    d["fp"] = _fingerprint(d)
    return d


def _fingerprint(d: dict) -> str:
    """Short hash of what an entity looks like now. Pass it back as expected_fp to
    an edit tool: if the user changed the entity in the meantime, the edit is refused."""
    import hashlib
    import json
    body = {k: v for k, v in d.items() if k != "fp"}
    return hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:10]


class NotExecuted(RuntimeError):
    """Raised before anything was changed in the drawing."""


def _norm_doc(doc) -> str:
    return os.path.normcase(doc.FullName or doc.Name or "")


def _bind(doc) -> None:
    """Remember which drawing Claude is working on. Edits are refused if another
    drawing becomes active (the user switched tabs) until Claude looks again."""
    _state["bound"] = _norm_doc(doc)
    _state["bound_name"] = doc.Name


def _resolve_all(doc, handles: list[str], expected_fp: dict | None = None) -> list:
    """Find every entity BEFORE changing any of them, so an edit never stops halfway
    because of a missing handle. With expected_fp, also refuse if an entity changed."""
    ents, missing, changed = [], [], []
    for h in handles:
        try:
            ent = doc.HandleToObject(h)
        except Exception:
            missing.append(h)
            continue
        if expected_fp and h in expected_fp:
            now = _describe(ent)["fp"]
            if now != expected_fp[h]:
                changed.append(h)
        ents.append(ent)
    if missing or changed:
        parts = []
        if missing:
            parts.append(f"לא נמצאו (נמחקו או הוחלפו): {', '.join(missing[:30])}")
        if changed:
            parts.append(f"השתנו מאז הקריאה, כנראה נערכו ידנית ב-AutoCAD: {', '.join(changed[:30])}")
        raise NotExecuted("לא שיניתי כלום. " + " | ".join(parts) + ". תקרא שוב (query_entities) ותחליט.")
    return ents


def _in_window(bb, window):
    if not window or not bb:
        return True
    x1, y1, x2, y2 = min(window[0], window[2]), min(window[1], window[3]), max(window[0], window[2]), max(window[1], window[3])
    return bb[0] >= x1 and bb[1] >= y1 and bb[2] <= x2 and bb[3] <= y2


# --- proposal mode: new work goes to separate CLAUDE__<layer> layers -------

PROPOSAL_PREFIX = "CLAUDE__"
PROPOSAL_COLOR = 6  # magenta, stands out
_state: dict[str, Any] = {"proposal": False, "op_open": False, "op_name": None}


def _proposal_layer(doc, orig: str) -> str:
    if orig.upper().startswith(PROPOSAL_PREFIX):
        return orig
    name = PROPOSAL_PREFIX + orig
    lay = doc.Layers.Add(name)
    lay.color = PROPOSAL_COLOR
    return name


def _apply_layer(ent, layer: str | None):
    target = layer or (ent.Layer if _state["proposal"] else None)
    if _state["proposal"] and target:
        target = _proposal_layer(_doc(), target)
    if target:
        ent.Layer = target
    return ent


# ---------------------------------------------------------------------------
# Drawing info
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def get_drawing_info() -> dict:
    """Info about the active drawing: name, path, units, extents, current layer,
    open drawings. Call this first, before drawing anything, to learn the units."""
    acad = _acad()
    doc = _doc()
    _bind(doc)
    units = doc.GetVariable("INSUNITS")
    ext_min = doc.GetVariable("EXTMIN")
    ext_max = doc.GetVariable("EXTMAX")
    return {
        "connector_version": VERSION,
        "autocad_version": acad.Version,
        "name": doc.Name,
        "path": doc.FullName,
        "saved": bool(doc.Saved),
        "is_claude_working_copy": _is_working_copy(doc),
        "editing_allowed": _is_working_copy(doc) and not _state.get("read_only"),
        "edit_rule": "The original is never edited. To change anything call open_working_copy first.",
        "units": _INSUNITS.get(units, f"code {units}"),
        "extents": [round(ext_min[0], 2), round(ext_min[1], 2), round(ext_max[0], 2), round(ext_max[1], 2)],
        "current_layer": doc.ActiveLayer.Name,
        "active_space": "model" if doc.ActiveSpace == 1 else "paper",
        "modelspace_entities": doc.ModelSpace.Count,
        "open_drawings": [acad.Documents.Item(i).Name for i in range(acad.Documents.Count)],
    }


@mcp.tool()
@_retry
def list_layers() -> list[dict]:
    """All layers with color, on/off, frozen, locked, and entity counts in model space."""
    doc = _doc()
    counts: dict[str, int] = {}
    for ent in doc.ModelSpace:
        counts[ent.Layer] = counts.get(ent.Layer, 0) + 1
    out = []
    for lay in doc.Layers:
        out.append({
            "name": lay.Name,
            "color": lay.color,
            "on": bool(lay.LayerOn),
            "frozen": bool(lay.Freeze),
            "locked": bool(lay.Lock),
            "entities": counts.get(lay.Name, 0),
        })
    return out


@mcp.tool()
@_retry
def list_blocks() -> list[dict]:
    """Block definitions in the drawing (furniture, symbols) with how many times
    each is placed in model space."""
    doc = _doc()
    counts: dict[str, int] = {}
    for ent in doc.ModelSpace:
        if ent.ObjectName == "AcDbBlockReference":
            n = ent.EffectiveName
            counts[n] = counts.get(n, 0) + 1
    out = []
    for blk in doc.Blocks:
        n = blk.Name
        if n.startswith("*") or blk.IsLayout or blk.IsXRef:
            continue
        out.append({"name": n, "placed": counts.get(n, 0), "entities_inside": blk.Count})
    return sorted(out, key=lambda b: (-b["placed"], b["name"]))


_DXF_TYPES = {
    "line": "LINE", "polyline": "LWPOLYLINE,POLYLINE", "2dpolyline": "POLYLINE", "blockreference": "INSERT",
    "text": "TEXT", "mtext": "MTEXT", "circle": "CIRCLE", "arc": "ARC", "hatch": "HATCH",
    "dimension": "DIMENSION", "alignedimension": "DIMENSION", "rotateddimension": "DIMENSION",
    "ellipse": "ELLIPSE", "spline": "SPLINE", "point": "POINT", "solid": "SOLID", "leader": "LEADER",
    "mleader": "MULTILEADER",
}


def _type_matches(object_name: str, et: str) -> bool:
    name = object_name.lower().replace("acdb", "")
    if et in ("dimension", "alignedimension", "rotateddimension"):
        return "dimension" in name if et == "dimension" else name == et
    if et == "polyline":
        return name in ("polyline", "2dpolyline")
    return name == et


def _escape_wild(name: str) -> str:
    # AutoCAD selection filters treat # @ . * ? ~ [ ] - , ` as wildcards; ` escapes.
    return "".join("`" + c if c in "#@.*?~[]-,`" else c for c in name)


def _select_modelspace(doc, layer: str | None, et: str | None):
    """Let AutoCAD do the filtering (selection set with DXF codes 8 = layer, 0 = type).
    Returns a list of entities, or None if the selection set could not be used."""
    pythoncom, client = _com()
    codes, vals = [410], ["Model"]
    if layer:
        codes.append(8)
        vals.append(_escape_wild(layer))
    if et:
        dxf = _DXF_TYPES.get(et)
        if not dxf:
            return None
        codes.append(0)
        vals.append(dxf)
    name = "CLAUDE_QUERY"
    try:
        doc.SelectionSets.Item(name).Delete()
    except Exception:
        pass
    ss = doc.SelectionSets.Add(name)
    try:
        ft = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_I2, tuple(codes))
        fd = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_VARIANT, tuple(vals))
        ss.Select(5, pythoncom.Missing, pythoncom.Missing, ft, fd)  # 5 = acSelectionSetAll
        return [ss.Item(i) for i in range(ss.Count)]
    finally:
        try:
            ss.Delete()
        except Exception:
            pass


@mcp.tool()
@_retry
def query_entities(
    layer: str | None = None,
    entity_type: str | None = None,
    block_name: str | None = None,
    window: list[float] | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict:
    """Find entities in model space and describe them (handle, layer, geometry,
    bbox, and for texts: style and backward). Large results come in pages: use
    offset (0, 200, 400...) and 'next_offset' from the answer. Filters (all optional, combined with AND):
    - layer: exact layer name (case-insensitive)
    - entity_type: e.g. Line, Polyline, BlockReference, Text, MText, Circle, Hatch, Dimension
    - block_name: only block references of this block
    - window: [x1, y1, x2, y2] - only entities fully inside this rectangle
    Each entity has 'fp' (fingerprint). Pass {handle: fp} as expected_fp to an edit
    tool so the edit is refused if the user changed that entity meanwhile.
    Use the returned handles with move/rotate/delete/measure tools."""
    doc = _doc()
    _bind(doc)
    lay = layer.lower() if layer else None
    et = entity_type.lower().replace("acdb", "") if entity_type else None
    bn = block_name.lower() if block_name else None
    source, skipped = "selection_filter", 0
    try:
        ents = _select_modelspace(doc, layer, et)
    except Exception:
        ents = None
    if ents is None:
        source, ents = "scan", doc.ModelSpace
    found, total = [], 0
    for ent in ents:
        try:
            if lay and ent.Layer.lower() != lay:
                continue
            if et and not _type_matches(ent.ObjectName, et):
                continue
            if bn and (ent.ObjectName != "AcDbBlockReference" or ent.EffectiveName.lower() != bn):
                continue
            if window and not _in_window(_bbox(ent), window):
                continue
        except Exception:
            skipped += 1  # an object AutoCAD can't describe (proxy etc.); don't fail the whole query
            continue
        total += 1
        if total > offset and len(found) < limit:
            found.append(_describe(ent))
    out = {"drawing": doc.Name, "total_matching": total, "returned": len(found), "offset": offset,
           "entities": found, "method": source}
    if offset + len(found) < total:
        out["next_offset"] = offset + len(found)
    if skipped:
        out["unreadable_skipped"] = skipped
    return out


@mcp.tool()
@_retry
def get_entity(handle: str) -> dict:
    """Full description of one entity by its handle."""
    return _describe(_ent_by_handle(_doc(), handle))


# ---------------------------------------------------------------------------
# Layers
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def create_layer(name: str, color: int = 7, set_current: bool = False) -> str:
    """Create a layer (or reuse it if it exists). color is an AutoCAD Color Index
    (1 red, 2 yellow, 3 green, 4 cyan, 5 blue, 6 magenta, 7 white/black, 8 gray...)."""
    doc = _doc()
    lay = doc.Layers.Add(name)
    lay.color = int(color)
    if set_current:
        doc.ActiveLayer = lay
    return f"Layer '{name}' ready" + (" and current" if set_current else "")


@mcp.tool()
@_retry
def set_current_layer(name: str) -> str:
    """Make an existing layer current."""
    doc = _doc()
    doc.ActiveLayer = doc.Layers.Item(name)
    return f"Current layer: {name}"


@mcp.tool()
@_retry
def set_layer_state(name: str, on: bool | None = None, frozen: bool | None = None, locked: bool | None = None) -> str:
    """Turn a layer on/off, freeze/thaw, lock/unlock."""
    lay = _doc().Layers.Item(name)
    if on is not None:
        lay.LayerOn = on
    if frozen is not None:
        lay.Freeze = frozen
    if locked is not None:
        lay.Lock = locked
    return f"Layer '{name}' updated"


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def draw_line(x1: float, y1: float, x2: float, y2: float, layer: str | None = None) -> str:
    """Draw a line. Returns the new handle."""
    ent = _space(_doc()).AddLine(_pt(x1, y1), _pt(x2, y2))
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def draw_polyline(points: list[list[float]], closed: bool = False, layer: str | None = None) -> str:
    """Draw a lightweight polyline through [[x, y], ...]. Returns the handle."""
    if len(points) < 2:
        raise ValueError("Need at least 2 points")
    ent = _space(_doc()).AddLightWeightPolyline(_pts2d(points))
    ent.Closed = closed
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def draw_rectangle(
    x: float, y: float, width: float, height: float,
    rotation_deg: float = 0.0, layer: str | None = None,
) -> str:
    """Draw a closed rectangle with lower-left corner (x, y), rotated around that
    corner. Good for tables, beds, counters, cabinets. Returns the handle."""
    a = _rad(rotation_deg)
    ca, sa = math.cos(a), math.sin(a)
    local = [(0, 0), (width, 0), (width, height), (0, height)]
    pts = [[x + px * ca - py * sa, y + px * sa + py * ca] for px, py in local]
    return draw_polyline(pts, True, layer)


@mcp.tool()
@_retry
def draw_circle(cx: float, cy: float, radius: float, layer: str | None = None) -> str:
    """Draw a circle. Returns the handle."""
    ent = _space(_doc()).AddCircle(_pt(cx, cy), float(radius))
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def draw_arc(cx: float, cy: float, radius: float, start_deg: float, end_deg: float, layer: str | None = None) -> str:
    """Draw an arc counter-clockwise from start_deg to end_deg (e.g. door swing)."""
    ent = _space(_doc()).AddArc(_pt(cx, cy), float(radius), _rad(start_deg), _rad(end_deg))
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def add_text(
    text: str, x: float, y: float, height: float,
    rotation_deg: float = 0.0, width: float = 0.0, layer: str | None = None,
) -> str:
    """Add multiline text (MText; supports Hebrew). width 0 = no wrapping.
    Returns the handle."""
    ent = _space(_doc()).AddMText(_pt(x, y), float(width), text)
    ent.Height = float(height)
    ent.Rotation = _rad(rotation_deg)
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def add_aligned_dimension(x1: float, y1: float, x2: float, y2: float, offset: float, layer: str | None = None) -> str:
    """Add an aligned dimension between two points; offset = distance of the
    dimension line from the measured line (positive = left of direction p1->p2)."""
    dx, dy = x2 - x1, y2 - y1
    ln = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / ln, dx / ln
    mx, my = (x1 + x2) / 2 + nx * offset, (y1 + y2) / 2 + ny * offset
    ent = _space(_doc()).AddDimAligned(_pt(x1, y1), _pt(x2, y2), _pt(mx, my))
    return _apply_layer(ent, layer).Handle


@mcp.tool()
@_retry
def insert_block(
    name_or_path: str, x: float, y: float,
    rotation_deg: float = 0.0, scale: float = 1.0, layer: str | None = None,
) -> dict:
    """Place a block. name_or_path is either a block already defined in the
    drawing (see list_blocks) or a full path to a .dwg file (a catalogue item),
    which is then defined in the drawing. Returns handle and bbox."""
    doc = _doc()
    src = name_or_path
    if src.lower().endswith(".dwg") and not os.path.isfile(src):
        raise FileNotFoundError(src)
    ent = _space(doc).InsertBlock(_pt(x, y), src, float(scale), float(scale), float(scale), _rad(rotation_deg))
    _apply_layer(ent, layer)
    return _describe(ent)


# ---------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def move_entity(handle: str, dx: float, dy: float, expected_fp: str | None = None) -> dict:
    """Move an entity by (dx, dy). expected_fp (from query_entities) = refuse if it changed."""
    ent = _resolve_all(_doc(), [handle], {handle: expected_fp} if expected_fp else None)[0]
    ent.Move(_pt(0, 0), _pt(dx, dy))
    return _describe(ent)


@mcp.tool()
@_retry
def rotate_entity(handle: str, base_x: float, base_y: float, angle_deg: float) -> dict:
    """Rotate an entity around a base point (counter-clockwise, degrees)."""
    ent = _resolve_all(_doc(), [handle])[0]
    ent.Rotate(_pt(base_x, base_y), _rad(angle_deg))
    return _describe(ent)


@mcp.tool()
@_retry
def copy_entity(handle: str, dx: float, dy: float) -> dict:
    """Copy an entity and move the copy by (dx, dy). Returns the copy."""
    ent = _resolve_all(_doc(), [handle])[0].Copy()
    ent.Move(_pt(0, 0), _pt(dx, dy))
    _apply_layer(ent, None)
    return _describe(ent)


@mcp.tool()
@_retry
def mirror_entity(handle: str, x1: float, y1: float, x2: float, y2: float, keep_original: bool = False) -> dict:
    """Mirror an entity across the line (x1,y1)-(x2,y2)."""
    ent = _resolve_all(_doc(), [handle])[0]
    new = ent.Mirror(_pt(x1, y1), _pt(x2, y2))
    _apply_layer(new, None)
    if not keep_original:
        ent.Delete()
    return _describe(new)


def _each(handles, ents, action) -> dict:
    """Apply action to every entity; report exactly which ones changed."""
    done, failed = [], []
    for h, ent in zip(handles, ents):
        try:
            action(ent)
            done.append(h)
        except Exception as exc:
            failed.append({"handle": h, "error": str(exc)[:120]})
    return {"changed": len(done), "failed": failed, "changed_handles": done[:200]}


@mcp.tool()
@_retry
def set_entity_layer(handles: list[str], layer: str, expected_fp: dict[str, str] | None = None) -> dict:
    """Move entities to a layer. All handles are checked first; nothing changes if one
    is missing. expected_fp {handle: fp} from query_entities = refuse if the user changed them."""
    doc = _doc()
    ents = _resolve_all(doc, handles, expected_fp)
    try:
        doc.Layers.Item(layer)
    except Exception:
        raise NotExecuted(f"השכבה '{layer}' לא קיימת. לא שיניתי כלום - קודם create_layer.")
    out = _each(handles, ents, lambda e: setattr(e, "Layer", layer))
    out["layer"] = layer
    return out


@mcp.tool()
@_retry
def delete_entities(handles: list[str], expected_fp: dict[str, str] | None = None) -> dict:
    """Delete entities by handle (undo in AutoCAD with U / Ctrl+Z if needed). All
    handles are checked first. expected_fp {handle: fp} = refuse if the user changed them."""
    doc = _doc()
    ents = _resolve_all(doc, handles, expected_fp)
    return _each(handles, ents, lambda e: e.Delete())


@mcp.tool()
@_retry
def edit_text(handle: str, new_text: str, expected_fp: str | None = None) -> str:
    """Replace the content of a Text/MText entity. Keeps it as one text object.
    expected_fp (from query_entities) = refuse if the user changed the text meanwhile."""
    ent = _resolve_all(_doc(), [handle], {handle: expected_fp} if expected_fp else None)[0]
    ent.TextString = new_text
    return "Text updated"


@mcp.tool()
@_retry
def list_text_styles() -> list[dict]:
    """Text styles in the drawing: font file, big font, height, width factor and the
    generation flags (backward / upside down). Hebrew SHX fonts like GIL usually need
    'backward'. Read only."""
    out = []
    for st in _doc().TextStyles:
        d = {"name": st.Name}
        for key, attr in (("font_file", "fontFile"), ("big_font", "BigFontFile"), ("height", "Height"),
                          ("width_factor", "Width")):
            try:
                v = getattr(st, attr)
                d[key] = round(v, 4) if isinstance(v, float) else v
            except Exception:
                pass
        try:
            flag = int(st.TextGenerationFlag)
            d["backward"] = bool(flag & 2)
            d["upside_down"] = bool(flag & 4)
        except Exception:
            pass
        out.append(d)
    return out


@mcp.tool()
@_retry
def set_text_style(
    handles: list[str], style: str | None = None, backward: bool | None = None,
    expected_fp: dict[str, str] | None = None,
) -> dict:
    """Change the text style (e.g. 'GIL') and/or the backward flag of existing texts,
    keeping each text as one object (nothing is exploded). backward applies to single-
    line Text only; MText has no backward flag and is reported in 'skipped'. All handles
    are checked first; expected_fp {handle: fp} = refuse if the user changed them."""
    if style is None and backward is None:
        raise NotExecuted("לא נמסר מה לשנות: style או backward.")
    doc = _doc()
    if style is not None:
        try:
            doc.TextStyles.Item(style)
        except Exception:
            raise NotExecuted(f"סגנון הטקסט '{style}' לא קיים בשרטוט. לא שיניתי כלום (list_text_styles).")
    ents = _resolve_all(doc, handles, expected_fp)
    skipped = []
    for h, e in zip(handles, ents):
        if e.ObjectName not in ("AcDbText", "AcDbMText"):
            skipped.append({"handle": h, "why": f"not text ({e.ObjectName})"})
    if skipped and len(skipped) == len(handles):
        raise NotExecuted("אף אחד מהאובייקטים אינו טקסט.")
    texts = [(h, e) for h, e in zip(handles, ents) if e.ObjectName in ("AcDbText", "AcDbMText")]

    def act(e):
        if style is not None:
            e.StyleName = style
        if backward is not None:
            if e.ObjectName == "AcDbText":
                e.Backward = bool(backward)
            else:
                skipped.append({"handle": e.Handle, "why": "MText has no backward flag"})

    out = _each([h for h, _ in texts], [e for _, e in texts], act)
    out["skipped"] = skipped
    return out


@mcp.tool()
@_retry
def move_layer_contents(
    from_layers: list[str], to_layer: str, entity_types: list[str] | None = None,
    delete_empty_source: bool = False,
) -> dict:
    """Move EVERYTHING on the given layers (model space) to to_layer in one step, e.g.
    'wall BK' -> 'wall'. Optional entity_types limits it (Line, Text, Dimension...).
    Checks first that every source layer and the target layer exist; nothing changes if
    one is missing. Reports how many moved per layer and any that failed.
    delete_empty_source=true removes a source layer only if it ended up empty
    (ask the user first). Wrap in begin_operation/end_operation for one undo step."""
    doc = _doc()
    layers = {l.Name.lower(): l.Name for l in doc.Layers}
    missing = [n for n in list(from_layers) + [to_layer] if n.lower() not in layers]
    if missing:
        raise NotExecuted(f"שכבות לא קיימות: {', '.join(missing)}. לא שיניתי כלום.")
    if to_layer.lower() in {n.lower() for n in from_layers}:
        raise NotExecuted("שכבת היעד היא גם שכבת מקור. לא שיניתי כלום.")
    src = {n.lower() for n in from_layers}
    types_ = [t.lower().replace("acdb", "") for t in entity_types] if entity_types else None
    targets, skipped = [], 0
    for ent in doc.ModelSpace:
        try:
            if ent.Layer.lower() not in src:
                continue
            if types_ and not any(_type_matches(ent.ObjectName, t) for t in types_):
                continue
            targets.append(ent)
        except Exception:
            skipped += 1
    per_layer: dict[str, int] = {}
    failed = []
    for ent in targets:
        try:
            old = ent.Layer
            ent.Layer = layers[to_layer.lower()]
            per_layer[old] = per_layer.get(old, 0) + 1
        except Exception as exc:
            failed.append({"handle": getattr(ent, "Handle", "?"), "error": str(exc)[:120]})
    removed = []
    if delete_empty_source and not failed:
        for n in from_layers:
            still = 0
            for ent in doc.ModelSpace:
                try:
                    still += ent.Layer.lower() == n.lower()
                except Exception:
                    pass
            if not still:
                try:
                    doc.Layers.Item(layers[n.lower()]).Delete()
                    removed.append(n)
                except Exception:
                    pass  # used inside blocks or current layer - left as is
    out = {"to_layer": layers[to_layer.lower()], "moved": sum(per_layer.values()), "per_layer": per_layer,
           "failed": failed, "source_layers_removed": removed}
    if skipped:
        out["unreadable_skipped"] = skipped
    return out


def _dpi_aware() -> None:
    import ctypes
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # per-monitor v2
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


@mcp.tool()
@_retry
def view_screen(max_size: int = 1800):
    """LOOK at the AutoCAD window exactly as the user sees it right now - real fonts (GIL),
    colours, linetypes, every visible layer - without plotting or changing anything
    (the view is not zoomed or moved; use zoom first if Claude may move the view).
    Returns a PNG. If AutoCAD is minimized the picture is meaningless and an error is
    returned instead."""
    import ctypes
    import win32gui  # noqa: WPS433 (Windows only)
    import win32ui  # noqa: WPS433
    from PIL import Image as PILImage
    acad = _acad()
    hwnd = int(acad.HWND)
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        raise NotExecuted("AutoCAD ממוזער - אין מה לצלם. צריך לפתוח את החלון.")
    _dpi_aware()
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    w, h = right - left, bottom - top
    if w <= 0 or h <= 0:
        raise RuntimeError("AutoCAD window has no size")
    hdc = win32gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(hdc)
    mem = src.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    try:
        bmp.CreateCompatibleBitmap(src, w, h)
        mem.SelectObject(bmp)
        user32.PrintWindow(hwnd, mem.GetSafeHdc(), 2)  # 2 = PW_RENDERFULLCONTENT
        img = PILImage.frombuffer("RGB", (w, h), bmp.GetBitmapBits(True), "raw", "BGRX", 0, 1)
    finally:
        try:
            win32gui.DeleteObject(bmp.GetHandle())
        except Exception:
            pass
        mem.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd, hdc)
    if img.getextrema() in (((0, 0), (0, 0), (0, 0)),):
        raise RuntimeError("The capture came out black (window covered or GPU). Use view_drawing instead.")
    img.thumbnail((max_size, max_size))
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    doc = _doc()
    return [f"AutoCAD window as the user sees it: {doc.Name}, {w}x{h}px", _Image(data=buf.getvalue(), format="png")]


# ---------------------------------------------------------------------------
# Measuring
# ---------------------------------------------------------------------------


@mcp.tool()
def distance(x1: float, y1: float, x2: float, y2: float) -> float:
    """Distance between two points (pure math, drawing units)."""
    return round(math.hypot(x2 - x1, y2 - y1), 3)


@mcp.tool()
@_retry
def measure_area(handles: list[str]) -> dict:
    """Area and perimeter of closed polylines / circles / hatches, and the total.
    Area is in square drawing units."""
    doc = _doc()
    items, total = [], 0.0
    for h in handles:
        ent = _ent_by_handle(doc, h)
        area = float(ent.Area)
        per = None
        for attr in ("Length", "Circumference"):
            try:
                per = float(getattr(ent, attr))
                break
            except Exception:
                continue
        items.append({"handle": h, "area": round(area, 3), "perimeter": round(per, 3) if per else None})
        total += area
    return {"items": items, "total_area": round(total, 3)}


# ---------------------------------------------------------------------------
# View, files, export
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def zoom(mode: str = "extents", window: list[float] | None = None) -> str:
    """Zoom the AutoCAD view: mode 'extents', or 'window' with [x1, y1, x2, y2]."""
    acad = _acad()
    if mode == "window" and window:
        acad.ZoomWindow(_pt(window[0], window[1]), _pt(window[2], window[3]))
    else:
        acad.ZoomExtents()
    return "Zoomed"


@mcp.tool()
@_retry
def backup_drawing() -> str:
    """Save a timestamped backup copy of the drawing file as it is on disk,
    next to the original. Call this BEFORE making big changes."""
    doc = _doc()
    path = doc.FullName
    if not path or not os.path.isfile(path):
        raise RuntimeError("The drawing has not been saved to disk yet.")
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base, ext = os.path.splitext(path)
    dst = f"{base}_backup_{stamp}{ext}"
    shutil.copy2(path, dst)
    return dst


@mcp.tool()
@_retry
def save_drawing() -> dict:
    """Save the active drawing (QSAVE) and check that the file on disk really changed:
    new modification time, non-empty file, AutoCAD reports no unsaved changes, plus
    the file's SHA-256 so a later check can tell if it changed again."""
    import hashlib
    doc = _doc()
    if not _is_working_copy(doc):      # second lock, independent of _guard_tools
        raise NotExecuted(f"'{doc.Name}' הוא קובץ מקור. לא נשמר דבר.")
    path = doc.FullName
    before = os.path.getmtime(path) if path and os.path.isfile(path) else None
    doc.Save()
    after = None
    for _ in range(20):
        if path and os.path.isfile(path):
            after = os.path.getmtime(path)
            if before is None or after > before:
                break
        time.sleep(0.25)
    size = os.path.getsize(path) if path and os.path.isfile(path) else 0
    sha = None
    if size:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        sha = h.hexdigest()
    verified = bool(size) and (before is None or (after or 0) > before) and bool(doc.Saved)
    out = {"file": path, "verified": verified, "bytes": size, "sha256": sha,
           "autocad_says_saved": bool(doc.Saved)}
    if not verified:
        out["warning"] = "לא הצלחתי לאמת שהשמירה נכתבה לדיסק. לבדוק בעיניים לפני שמדווחים שנשמר."
    return out


@mcp.tool()
@_retry
def export_pdf(output_path: str | None = None, layout: str | None = None) -> str:
    """Export the active layout (or a named layout / 'Model') to PDF with
    'DWG To PDF.pc3', plotting the extents scaled to fit. Default output is next
    to the drawing with the same name."""
    doc = _doc()
    prev_layout = doc.ActiveLayout
    if layout:
        doc.ActiveLayout = doc.Layouts.Item(layout)
    lay = doc.ActiveLayout
    saved = {}
    for attr in ("ConfigName", "PlotType", "StandardScale", "CenterPlot"):
        try:
            saved[attr] = getattr(lay, attr)
        except Exception:
            pass
    prev_bg = doc.GetVariable("BACKGROUNDPLOT")
    if not output_path:
        base = os.path.splitext(doc.FullName or os.path.join(os.path.expanduser("~"), "Documents", doc.Name))[0]
        output_path = f"{base}_{lay.Name}.pdf"
    try:
        lay.RefreshPlotDeviceInfo()
        lay.ConfigName = "DWG To PDF.pc3"
        lay.PlotType = 1  # acExtents
        lay.StandardScale = 0  # acScaleToFit
        lay.CenterPlot = True
        doc.SetVariable("BACKGROUNDPLOT", 0)
        ok = doc.Plot.PlotToFile(output_path)
    finally:
        for attr, val in saved.items():
            try:
                setattr(lay, attr, val)
            except Exception:
                pass
        doc.SetVariable("BACKGROUNDPLOT", prev_bg)
        if layout:
            doc.ActiveLayout = prev_layout
    if not ok:
        raise RuntimeError("AutoCAD refused to plot. Check the layout's page setup.")
    return output_path



# ---------------------------------------------------------------------------
# Safe work: undo groups and proposal mode
# ---------------------------------------------------------------------------


@mcp.tool()
@_retry
def begin_operation(name: str) -> str:
    """Start a named operation (e.g. 'furniture layout option A'). Everything done
    until end_operation becomes ONE undo step in AutoCAD, so the user can cancel the
    whole thing with a single Ctrl+Z / undo_last_operation. Always wrap a
    multi-step change in begin_operation / end_operation."""
    doc = _doc()
    if _state["op_open"]:
        doc.EndUndoMark()
    doc.StartUndoMark()
    _state["op_open"], _state["op_name"] = True, name
    return f"Operation '{name}' started"


@mcp.tool()
@_retry
def end_operation() -> str:
    """Close the operation started with begin_operation."""
    if not _state["op_open"]:
        return "No operation was open"
    _doc().EndUndoMark()
    name = _state["op_name"]
    _state["op_open"], _state["op_name"] = False, None
    return f"Operation '{name}' closed (one undo step)"


@mcp.tool()
@_retry
def undo_last_operation() -> dict:
    """Undo Claude's last operation (a whole operation if begin/end_operation were used). Refuses if the
    drawing changed after Claude's last edit (object count, newest objects, and the objects Claude touched),
    to avoid undoing something the user did. Checks the result."""
    doc = _doc()
    last = _state.get("after_edit")
    if not last or last["doc"] != _norm_doc(doc):
        raise NotExecuted("אין פעולה של Claude לבטל בשרטוט הזה (או שהמחבר הופעל מחדש). לא ביטלתי כלום.")
    if _state["op_open"]:
        end_operation()
    now = _state_mark(doc)
    if now != last["mark"]:
        raise NotExecuted("השרטוט השתנה אחרי הפעולה האחרונה שלי, כנראה נערך ידנית. לא ביטלתי כלום כדי לא לבטל עבודה. "
                          "אפשר לבטל ידנית עם Ctrl+Z, או לחזור לעותק קודם.")
    before = doc.ModelSpace.Count
    doc.SendCommand("_.UNDO 1 ")
    for _ in range(40):
        time.sleep(0.25)
        try:
            if doc.GetVariable("CMDACTIVE") == 0 and _state_mark(doc) != now:
                break
        except Exception:
            continue
    changed = _state_mark(doc) != now
    _state["after_edit"] = None
    return {"undone": changed, "entities_before": before, "entities_now": doc.ModelSpace.Count,
            "note": None if changed else "לא ראיתי שינוי בשרטוט. לבדוק עם view_drawing לפני שמדווחים."}


def _state_mark(doc) -> str:
    """What the drawing looks like now: number of objects, the last objects, and the ones Claude touched."""
    ms = doc.ModelSpace
    n = ms.Count
    parts = [str(n)]
    for i in range(max(0, n - 5), n):
        parts.append(_describe(ms.Item(i))["fp"])
    for h in _state.get("touched", [])[:40]:
        try:
            parts.append(_describe(doc.HandleToObject(h))["fp"])
        except Exception:
            parts.append("-")
    return "|".join(parts)


@mcp.tool()
@_retry
def set_proposal_mode(on: bool) -> str:
    """Proposal mode: while ON, every new or copied entity is put on a parallel
    magenta layer 'CLAUDE__<original layer>' instead of the real one, so the user
    can see Claude's proposal separately, turn it on/off, and then
    accept_proposal or reject_proposal. Turn it ON before suggesting layouts.
    Note: move/rotate of EXISTING entities still changes them directly."""
    _state["proposal"] = bool(on)
    return f"Proposal mode {'ON' if on else 'OFF'}"


def _proposal_layers(doc) -> list[str]:
    return [l.Name for l in doc.Layers if l.Name.upper().startswith(PROPOSAL_PREFIX)]


@mcp.tool()
@_retry
def proposal_summary() -> dict:
    """What is currently in the proposal layers (counts per layer and block)."""
    doc = _doc()
    layers = {n.upper() for n in _proposal_layers(doc)}
    per_layer: dict[str, int] = {}
    blocks: dict[str, int] = {}
    for ent in doc.ModelSpace:
        if ent.Layer.upper() in layers:
            per_layer[ent.Layer] = per_layer.get(ent.Layer, 0) + 1
            if ent.ObjectName == "AcDbBlockReference":
                blocks[ent.EffectiveName] = blocks.get(ent.EffectiveName, 0) + 1
    return {"proposal_mode": _state["proposal"], "layers": per_layer, "blocks": blocks}


@mcp.tool()
@_retry
def accept_proposal() -> str:
    """Move everything from CLAUDE__* layers to their real layers and remove the
    empty proposal layers. Only call when the user approves the proposal."""
    doc = _doc()
    names = _proposal_layers(doc)
    upper = {n.upper(): n for n in names}
    moved = 0
    for ent in list(doc.ModelSpace):
        if ent.Layer.upper() in upper:
            orig = ent.Layer[len(PROPOSAL_PREFIX):]
            doc.Layers.Add(orig)
            ent.Layer = orig
            moved += 1
    for n in names:
        try:
            doc.Layers.Item(n).Delete()
        except Exception:
            pass
    _state["proposal"] = False
    return f"Accepted: {moved} entities moved to their real layers"


@mcp.tool()
@_retry
def reject_proposal() -> str:
    """Delete everything on the CLAUDE__* proposal layers and remove them."""
    doc = _doc()
    names = _proposal_layers(doc)
    upper = {n.upper() for n in names}
    deleted = 0
    for ent in list(doc.ModelSpace):
        if ent.Layer.upper() in upper:
            ent.Delete()
            deleted += 1
    for n in names:
        try:
            doc.Layers.Item(n).Delete()
        except Exception:
            pass
    _state["proposal"] = False
    return f"Rejected: {deleted} proposal entities deleted"


# ---------------------------------------------------------------------------
# Seeing the drawing
# ---------------------------------------------------------------------------

import io as _io
import re as _re
import tempfile as _tempfile

from mcp.server.fastmcp import Image as _Image


def _pick_png_media(names) -> str | None:
    best, best_area = None, 0
    for n in names:
        m = _re.search(r"(\d+)(?:\.\d+)?_?x_?(\d+)", n)
        if not m:
            continue
        w, h = int(m.group(1)), int(m.group(2))
        if w * h > best_area and w <= 4000 and h <= 4000:
            best, best_area = n, w * h
    return best


def _plot_png(doc, window, path: str) -> None:
    pythoncom, client = _com()
    prev_layout = doc.ActiveLayout
    if prev_layout.Name != "Model":
        doc.ActiveLayout = doc.Layouts.Item("Model")
    lay = doc.ActiveLayout
    saved = {}
    for attr in ("ConfigName", "CanonicalMediaName", "PlotType", "StandardScale", "CenterPlot", "PlotRotation"):
        try:
            saved[attr] = getattr(lay, attr)
        except Exception:
            pass
    prev_bg = doc.GetVariable("BACKGROUNDPLOT")
    try:
        lay.ConfigName = "PublishToWeb PNG.pc3"
        lay.RefreshPlotDeviceInfo()
        media = _pick_png_media(lay.GetCanonicalMediaNames())
        if media:
            lay.CanonicalMediaName = media
        if window:
            ll = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(window[0]), float(window[1])))
            ur = client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, (float(window[2]), float(window[3])))
            lay.SetWindowToPlot(ll, ur)
            lay.PlotType = 4  # acWindow
        else:
            lay.PlotType = 1  # acExtents
        lay.StandardScale = 0  # fit
        lay.CenterPlot = True
        lay.PlotRotation = 0
        doc.SetVariable("BACKGROUNDPLOT", 0)
        if not doc.Plot.PlotToFile(path):
            raise RuntimeError("PNG plot failed")
    finally:
        for attr, val in saved.items():
            try:
                setattr(lay, attr, val)
                if attr == "ConfigName":
                    lay.RefreshPlotDeviceInfo()
            except Exception:
                pass
        doc.SetVariable("BACKGROUNDPLOT", prev_bg)
        if prev_layout.Name != "Model":
            doc.ActiveLayout = prev_layout


def _sketch_png(doc, window, size: int):
    """Fallback renderer: draws lines/polylines/arcs/circles and block outlines."""
    from PIL import Image as PILImage, ImageDraw

    ents = []
    for ent in doc.ModelSpace:
        bb = _bbox(ent)
        if bb is None or not _overlaps(bb, window):
            continue
        ents.append((ent, bb))
    if not ents:
        raise RuntimeError("Nothing to draw in that area")
    if window:
        x1, y1, x2, y2 = min(window[0], window[2]), min(window[1], window[3]), max(window[0], window[2]), max(window[1], window[3])
    else:
        x1 = min(b[0] for _, b in ents); y1 = min(b[1] for _, b in ents)
        x2 = max(b[2] for _, b in ents); y2 = max(b[3] for _, b in ents)
    w, h = max(x2 - x1, 1e-6), max(y2 - y1, 1e-6)
    k = (size - 40) / max(w, h)
    W, H = int(w * k) + 40, int(h * k) + 40
    img = PILImage.new("RGB", (W, H), "white")
    dr = ImageDraw.Draw(img)
    tx = lambda x: 20 + (x - x1) * k
    ty = lambda y: H - 20 - (y - y1) * k
    for ent, bb in ents:
        name = ent.ObjectName
        col = (200, 0, 200) if ent.Layer.upper().startswith(PROPOSAL_PREFIX) else (0, 0, 0)
        try:
            if name == "AcDbLine":
                s, e = ent.StartPoint, ent.EndPoint
                dr.line([tx(s[0]), ty(s[1]), tx(e[0]), ty(e[1])], fill=col)
            elif name == "AcDbPolyline":
                c = list(ent.Coordinates)
                pts = [(tx(c[i]), ty(c[i + 1])) for i in range(0, len(c), 2)]
                if ent.Closed:
                    pts.append(pts[0])
                dr.line(pts, fill=col)
            elif name in ("AcDbCircle", "AcDbArc"):
                c, r = ent.Center, ent.Radius
                box = [tx(c[0] - r), ty(c[1] + r), tx(c[0] + r), ty(c[1] - r)]
                if name == "AcDbCircle":
                    dr.ellipse(box, outline=col)
                else:
                    a0, a1 = math.degrees(ent.StartAngle), math.degrees(ent.EndAngle)
                    dr.arc(box, -a1, -a0, fill=col)
            elif name == "AcDbBlockReference":
                c2 = (0, 90, 200) if col == (0, 0, 0) else col
                dr.rectangle([tx(bb[0]), ty(bb[3]), tx(bb[2]), ty(bb[1])], outline=c2)
                dr.text((tx(bb[0]) + 2, ty(bb[3]) + 2), ent.EffectiveName[:20], fill=c2)
        except Exception:
            continue
    return img


def _overlaps(bb, window) -> bool:
    if not window:
        return True
    x1, y1, x2, y2 = min(window[0], window[2]), min(window[1], window[3]), max(window[0], window[2]), max(window[1], window[3])
    return not (bb[2] < x1 or bb[0] > x2 or bb[3] < y1 or bb[1] > y2)


@mcp.tool()
@_retry
def view_drawing(window: list[float] | None = None, max_size: int = 1600, method: str = "auto"):
    """LOOK at the drawing: returns a PNG image of model space (whole drawing, or
    window [x1, y1, x2, y2]). Use it to understand a plan before proposing, and to
    check your own work after every change. method: 'plot' (real AutoCAD
    rendering), 'sketch' (fast simplified drawing: blocks as blue boxes with
    names, proposal entities in magenta), or 'auto' (plot, fall back to sketch)."""
    from PIL import Image as PILImage

    doc = _doc()
    img, used, note = None, method, ""
    if method in ("auto", "plot"):
        path = os.path.join(_tempfile.gettempdir(), f"acad_view_{os.getpid()}.png")
        try:
            if os.path.exists(path):
                os.remove(path)
            _plot_png(doc, window, path)
            img = PILImage.open(path).convert("RGB")
            img.load()
            used = "plot"
        except Exception as exc:
            if method == "plot":
                raise
            note = f"plot failed ({exc}); showing sketch. "
    if img is None:
        img = _sketch_png(doc, window, max_size)
        used = "sketch"
    img.thumbnail((max_size, max_size))
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    caption = f"{note}method={used}, window={window or 'extents'}, units={_INSUNITS.get(doc.GetVariable('INSUNITS'), '?')}"
    return [caption, _Image(data=buf.getvalue(), format="png")]


# ---------------------------------------------------------------------------
# Studio tools (checks, rooms, schedules, placement, compare, 3D ...)
# ---------------------------------------------------------------------------

import sys as _sys

import studio as _studio

_studio.register(mcp, _sys.modules[__name__])

# Full geometry check. Optional: if it cannot load, the rest of the connector still works.
try:
    import live_check as _live_check

    _live_check.register(mcp, _sys.modules[__name__])
except Exception as _exc:
    print(f"live_check not loaded: {_exc}", file=_sys.stderr)
try:
    import scan_tools as _scan_tools

    _scan_tools.register(mcp, _sys.modules[__name__])
except Exception as _exc:  # the scan must never stop the connector from starting
    print(f"scan_tools not loaded: {_exc}", file=_sys.stderr)


# ---------------------------------------------------------------------------
# Source protection: the original drawing is NEVER edited.
# Edits are allowed only in a working copy created next to the original
# ("<name> - Claude <dd.mm> גרסה <n>.dwg"). A read-only switch blocks all edits.
# ---------------------------------------------------------------------------

import re as _re2

COPY_MARK = " - Claude "
_state["read_only"] = False

WRITE_TOOLS = {
    "create_layer", "set_current_layer", "set_layer_state", "draw_line", "draw_polyline",
    "draw_rectangle", "draw_circle", "draw_arc", "add_text", "add_aligned_dimension",
    "insert_block", "move_entity", "rotate_entity", "copy_entity", "mirror_entity",
    "set_entity_layer", "delete_entities", "edit_text", "save_drawing",
    "begin_operation", "end_operation", "undo_last_operation", "accept_proposal",
    "reject_proposal", "create_room", "tag_room", "area_table", "set_block_data",
    "replace_block", "place_along_line", "place_grid", "lighting_grid", "purge_drawing",
    "clear_check_marks", "set_text_style", "move_layer_contents",
}
WRITE_IF_ARG = {"furniture_schedule": "draw_table_at", "full_check": "mark"}  # writes only when this argument is given


def _is_working_copy(doc) -> bool:
    return COPY_MARK.lower() in (doc.Name or "").lower()


def _require_editable():
    if _state.get("read_only"):
        raise NotExecuted("מצב קריאה בלבד פעיל - לא משנים כלום. כדי לערוך: set_read_only(false).")
    doc = _doc()
    bound = _state.get("bound")
    if bound and _norm_doc(doc) != bound:
        raise NotExecuted(
            f"השרטוט הפעיל התחלף: עבדתי על '{_state.get('bound_name')}' ועכשיו פעיל '{doc.Name}'. "
            "לא שיניתי כלום. switch_drawing לשרטוט הנכון, או get_drawing_info כדי לעבוד על הפעיל."
        )
    if not _is_working_copy(doc):
        raise NotExecuted(
            f"'{doc.Name}' הוא קובץ מקור ולא נוגעים בו. קודם open_working_copy - "
            "נוצר עותק עבודה באותה תיקייה והעריכה מתבצעת רק בו."
        )


# --- journal: an honest receipt for every edit ----------------------------
_JOURNAL: list[dict] = []
_JOURNAL_MAX = 300
_JOURNAL_FILE = os.path.join(product.data_dir(), "journal.jsonl")


def _journal_save(entry: dict) -> None:
    """Keep receipts across Claude restarts (last 2000 lines, in the connector folder)."""
    import json
    try:
        row = {k: v for k, v in entry.items() if k != "key"}
        row["date"] = _dt.date.today().isoformat()
        with open(_JOURNAL_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        if os.path.getsize(_JOURNAL_FILE) > 2_000_000:
            with open(_JOURNAL_FILE, encoding="utf-8") as f:
                lines = f.readlines()[-2000:]
            with open(_JOURNAL_FILE, "w", encoding="utf-8") as f:
                f.writelines(lines)
    except Exception:
        pass  # the journal must never break an edit


def _args_key(name: str, kwargs: dict) -> str:
    import json
    return name + ":" + json.dumps(kwargs, sort_keys=True, ensure_ascii=False, default=str)


def _summary(result) -> str:
    text = str(result)
    return text if len(text) <= 300 else text[:300] + "..."


def _journal_call(name: str, fn, kwargs: dict):
    key = _args_key(name, kwargs)
    for e in reversed(_JOURNAL):
        if e["key"] == key and e["stage"] == "result_unknown" and not e.get("checked"):
            raise NotExecuted(
                f"הפעולה הזאת ({name}) כבר נשלחה ברישום #{e['id']} והתוצאה לא ידועה. "
                "לא שולחים שוב אוטומטית: קודם בודקים בשרטוט (query_entities / view_drawing), "
                f"ואז mark_checked({e['id']}, ...)."
            )
    entry = {"id": _JOURNAL[-1]["id"] + 1 if _JOURNAL else 1,
             "time": _dt.datetime.now().strftime("%H:%M:%S"), "tool": name,
             "args": _summary(kwargs), "key": key, "stage": "dispatching"}
    try:
        entry["drawing"] = _doc().Name
    except Exception:
        entry["drawing"] = None
    _JOURNAL.append(entry)
    del _JOURNAL[:-_JOURNAL_MAX]
    try:
        result = fn(**kwargs)
    except (NotExecuted, ValueError, FileNotFoundError) as exc:
        entry["stage"], entry["error"] = "not_executed", str(exc)[:300]
        _journal_save(entry)
        raise
    except Exception as exc:
        busy = _BUSY_HINT in str(exc)
        entry["stage"] = "not_executed" if busy else "result_unknown"
        entry["error"] = str(exc)[:300]
        _journal_save(entry)
        if busy:
            raise
        raise RuntimeError(
            f"{exc} | רישום #{entry['id']}: התוצאה לא ידועה - ייתכן שחלק בוצע. "
            "לבדוק בשרטוט לפני שמדווחים או שולחים שוב."
        ) from exc
    entry["stage"] = "partial" if isinstance(result, dict) and result.get("failed") else "completed"
    if name not in ("undo_last_operation", "save_drawing", "begin_operation", "end_operation"):
        try:                                   # what the drawing looks like right after Claude's edit (for a safe undo)
            hs = [str(h) for h in ([kwargs.get("handle")] + list(kwargs.get("handles") or [])) if h]
            _state["touched"] = (hs + _state.get("touched", []) if _state["op_open"] else hs)[:40]
            _state["after_edit"] = {"doc": _norm_doc(_doc()), "mark": _state_mark(_doc())}
        except Exception:
            _state["after_edit"] = None
    entry["result"] = _summary(result)
    _journal_save(entry)
    return result


def _guard_tools():
    tools = mcp._tool_manager._tools
    for name, tool in tools.items():
        if name in WRITE_TOOLS or name in WRITE_IF_ARG:
            orig = tool.fn
            arg = WRITE_IF_ARG.get(name)
            def wrapped(*a, __orig=orig, __arg=arg, __name=name, **k):
                writes = __arg is None or bool(k.get(__arg))
                if not writes:
                    return __orig(*a, **k)
                if a:
                    raise NotExecuted("internal: positional arguments are not supported")
                def run(**kw):
                    _require_editable()
                    return __orig(**kw)
                return _journal_call(__name, run, k)
            functools.update_wrapper(wrapped, orig)
            tool.fn = wrapped


@mcp.tool()
def get_journal(limit: int = 20, earlier_sessions: bool = False) -> list[dict]:
    """Receipts of the last edits, newest first: tool, drawing, and stage -
    completed / partial (some items failed, see result) / not_executed (refused before
    any change) / result_unknown (AutoCAD failed midway: check the drawing before
    reporting or repeating). earlier_sessions=true reads the saved receipts from before
    Claude was restarted. Read only."""
    if earlier_sessions:
        import json
        try:
            with open(_JOURNAL_FILE, encoding="utf-8") as f:
                rows = [json.loads(x) for x in f.readlines()[-max(1, int(limit)):]]
        except FileNotFoundError:
            rows = []
        return list(reversed(rows))
    out = []
    for e in reversed(_JOURNAL[-max(1, int(limit)):]):
        out.append({k: v for k, v in e.items() if k != "key"})
    return out


@mcp.tool()
def mark_checked(entry_id: int, outcome: str) -> str:
    """After checking the drawing for a result_unknown receipt, record what was found:
    outcome 'done' (the change is there) or 'not_done' (it isn't). Only then may the same
    edit be sent again. Changes nothing in the drawing."""
    if outcome not in ("done", "not_done"):
        raise ValueError("outcome must be 'done' or 'not_done'")
    for e in _JOURNAL:
        if e["id"] == int(entry_id):
            e["checked"], e["checked_outcome"] = True, outcome
            return f"רישום #{entry_id} סומן: {outcome}"
    raise ValueError(f"אין רישום #{entry_id}")


def _copy_base(path: str) -> str:
    base = os.path.splitext(path)[0]
    i = base.lower().find(COPY_MARK.lower())
    return base[:i] if i >= 0 else base


@mcp.tool()
@_retry
def open_working_copy(ignore_unsaved: bool = False) -> dict:
    """REQUIRED before any edit. Copies the active drawing to a new file in the
    SAME folder as the original, named '<name> - Claude <dd.mm> גרסה <n>.dwg',
    opens it in AutoCAD and makes it the active drawing. All edits happen only
    there; the original is never changed. If the active drawing is already a
    working copy, the next version is created from it (for another alternative).
    If the drawing has unsaved changes the copy would miss them, so this stops
    and asks the user to save first (or pass ignore_unsaved=true if they agree)."""
    if _state.get("read_only"):
        raise RuntimeError("מצב קריאה בלבד פעיל.")
    acad = _acad()
    doc = _doc()
    src = doc.FullName
    if not src or not os.path.isfile(src):
        raise RuntimeError("השרטוט עוד לא נשמר לדיסק - צריך לשמור אותו קודם.")
    if not doc.Saved and not ignore_unsaved:
        raise RuntimeError(
            "יש בשרטוט שינויים שלא נשמרו - העותק לא יכלול אותם. "
            "צריך לשמור (Ctrl+S) ואז לנסות שוב, או ignore_unsaved=true באישור המשתמש."
        )
    base = _copy_base(src)
    stamp = _dt.datetime.now().strftime("%d.%m")
    n = 1
    while True:
        dst = f"{base}{COPY_MARK}{stamp} גרסה {n}.dwg"
        if not os.path.exists(dst):
            break
        n += 1
    shutil.copy2(src, dst)
    new = acad.Documents.Open(dst)
    try:
        acad.ActiveDocument = new
    except Exception:
        new.Activate()
    _bind(_doc())
    return {"working_copy": dst, "copied_from": src, "active_drawing": _doc().Name,
            "note": "העריכה רק בעותק הזה. קובץ המקור לא השתנה."}


@mcp.tool()
@_retry
def list_working_copies() -> list[dict]:
    """Working copies (Claude versions) that exist next to the active drawing."""
    doc = _doc()
    src = doc.FullName
    if not src:
        return []
    base = os.path.basename(_copy_base(src))
    folder = os.path.dirname(src)
    out = []
    for f in sorted(os.listdir(folder)):
        if f.lower().startswith((base + COPY_MARK).lower()) and f.lower().endswith(".dwg"):
            p = os.path.join(folder, f)
            out.append({"file": f, "modified": _dt.datetime.fromtimestamp(os.path.getmtime(p)).strftime("%d.%m.%Y %H:%M"),
                        "active": os.path.normcase(p) == os.path.normcase(src)})
    return out


@mcp.tool()
@_retry
def switch_drawing(name: str) -> str:
    """Make another drawing that is already open in AutoCAD the active one (e.g.
    go back to the original, or to another working copy). Changes nothing."""
    acad = _acad()
    for i in range(acad.Documents.Count):
        d = acad.Documents.Item(i)
        if d.Name.lower() == name.lower():
            try:
                acad.ActiveDocument = d
            except Exception:
                d.Activate()
            _bind(d)
            return f"פעיל עכשיו: {d.Name}" + ("" if _is_working_copy(d) else " (קובץ מקור - קריאה בלבד)")
    raise RuntimeError(f"'{name}' לא פתוח ב-AutoCAD")


@mcp.tool()
def set_read_only(on: bool) -> str:
    """Read-only switch. ON: Claude can only look, measure, check and export -
    no edits anywhere, not even in a working copy. OFF: edits allowed in working
    copies only (the original is always protected)."""
    _state["read_only"] = bool(on)
    return "קריאה בלבד: פעיל" if on else "קריאה בלבד: כבוי (עריכה רק בעותק עבודה)"


_guard_tools()

