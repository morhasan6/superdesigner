"""Geometry check that opens the drawing itself (DXF) and measures it. Any domain, not only offices.

  python3 -I geometry_check.py plan.dxf --init check.json     # list layers, write a draft config to confirm
  python3 -I geometry_check.py check.json --out report        # report.json + report.png + report_marked.dxf

The source DXF is never changed. Every distance in the config and the report is cm, in local coordinates
(drawing point - origin). bbox / origin are given in drawing units. See references/geometry_check.md.
States: fail / missing / review / pass. What could not be read is "missing", never "pass".
"""
import argparse, json, math, os, re, sys
from collections import Counter

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points, polygonize, unary_union
from shapely.strtree import STRtree

CM = {1: 2.54, 4: 0.1, 5: 1.0, 6: 100.0}
NAMED = {"mm": 0.1, "cm": 1.0, "m": 100.0, "in": 2.54}
CATS = ("walls", "glass", "columns", "doors", "furniture", "chairs")
HINT = {"walls": r"WALL|BNIYA|קיר|גבס", "glass": r"GLASS|GLAZ|CURTAIN|MULLION|זכוכית|חלון|WINDOW",
        "columns": r"COLUMN|(^|[-_ ])COL($|[-_ ])|AMUD|עמוד", "doors": r"DOOR|DELET|דלת",
        "chairs": r"CHAIR|SEAT|כיסא|כסא", "furniture": r"FURN|RIHUT|ריהוט|SHED|SHELF"}
PROPOSAL = "claude__"      # the AutoCAD connector puts proposals on CLAUDE__<layer>
NOT_OBJECT = r"PLAN-CHECK|TEXT|DIM|NOTE|TAG|CLEAR|FLOW|טקסט|מידות"
SHAPES = {"LINE", "LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "ELLIPSE", "SPLINE", "SOLID", "TRACE"}
TOL = 2.0        # cm: overlap shallower than this is drawing noise


def base_layer(name):
    low = name.lower()
    return low[len(PROPOSAL):] if low.startswith(PROPOSAL) else low


def guess(name):
    name = name[len(PROPOSAL):] if name.lower().startswith(PROPOSAL) else name
    if re.search(NOT_OBJECT, name, re.I):
        return None
    return next((c for c, rx in HINT.items() if re.search(rx, name, re.I)), None)


# ---------- reading ----------
def _open(path):
    with open(path, "rb") as f:
        if re.match(rb"AC10\d\d", f.read(6)):
            raise ValueError("הקובץ הוא DWG. להמיר קודם עם scripts/dwg_to_dxf.sh")
    from ezdxf import recover
    return recover.readfile(path)[0]


def read(cfg, doc=None):
    """DXF -> cm geometry by category."""
    from ezdxf import path as ezpath
    doc = doc or _open(cfg["dxf"])
    code = doc.header.get("$INSUNITS", 0)
    if cfg.get("units"):
        k = NAMED[cfg["units"]]
    elif code in CM:
        k = CM[code]
    else:
        raise ValueError("אין יחידות בקובץ. לקבוע units לפי מידה ידועה")
    ox, oy = cfg.get("origin") or (0, 0)
    local = lambda p: ((p[0] - ox) * k, (p[1] - oy) * k)
    win = None
    if cfg.get("bbox"):
        a, b = local(cfg["bbox"][:2]), local(cfg["bbox"][2:])
        win = box(*a, *b)
    cat = {}
    for c in CATS:
        for name in cfg["layers"].get(c) or []:
            if cat.setdefault(base_layer(name), c) != c:
                raise ValueError(f"שכבה {name} מופיעה בשתי קטגוריות")
    chair_rx = cfg.get("chair_blocks")
    hidden = {l.dxf.name.lower() for l in doc.layers if l.is_off() or l.is_frozen()}
    D = {"k": k, "origin": (ox, oy), "win": win, "lines": {c: [] for c in CATS}, "doors": [], "items": [],
         "count": Counter(), "skipped": Counter(), "unused": Counter(), "hidden": Counter()}

    def line_of(e):
        pts = [local((v.x, v.y)) for v in ezpath.make_path(e).flattening(0.5 / k)]
        if getattr(e, "closed", False) or getattr(e, "is_closed", False):
            pts.append(pts[0])
        pts = [p for i, p in enumerate(pts) if not i or math.dist(p, pts[i - 1]) > 1e-6]
        return LineString(pts) if len(pts) > 1 else None

    def leaves(e, parent, depth=0):
        """Every simple entity under e, with its effective layer (layer 0 in a block inherits)."""
        lay = e.dxf.get("layer", "0")
        lay = parent if lay == "0" and parent else lay
        if e.dxftype() != "INSERT":
            yield e, lay
            return
        if depth > 8:
            D["skipped"]["בלוק מקונן מדי"] += 1
            return
        block = doc.blocks.get(e.dxf.name)
        if block is None or block.block.is_xref:
            D["skipped"]["XREF או בלוק חסר " + e.dxf.name] += 1
            return
        for one in (e.multi_insert() if e.mcount > 1 else [e]):
            for v in one.virtual_entities(skipped_entity_callback=lambda x, why: D["skipped"].update([x.dxftype()])):
                yield from leaves(v, lay, depth + 1)

    def keep(g):
        return g is not None and (win is None or g.intersects(win))

    def take_door(ents):
        for v, _ in ents:
            if v.dxftype() != "ARC":
                continue
            arc = line_of(v)
            c = v.ocs().to_wcs(v.dxf.center)
            hinge, r = local((c.x, c.y)), v.dxf.radius * k
            sweep = (v.dxf.end_angle - v.dxf.start_angle) % 360
            if keep(arc) and 40 <= r <= 200 and 30 <= sweep <= 180:
                D["doors"].append({"hinge": hinge, "r": r, "ends": (arc.coords[0], arc.coords[-1]),
                                   "swing": Polygon([hinge, *arc.coords]).buffer(0)})

    def take_item(ents, name, is_chair):
        ls = []
        for v, lay in ents:
            if v.dxftype() in SHAPES and not re.search(NOT_OBJECT, lay, re.I):
                try:
                    ls.append(line_of(v))
                except Exception:
                    D["skipped"][v.dxftype()] += 1
        ls = [x for x in ls if x is not None]
        if not ls or not any(map(keep, ls)):
            return
        shape, rough = footprint(ls)
        if shape is not None:
            D["items"].append({"name": name, "shape": shape, "rough": rough, "chair": is_chair, "block": True})

    loose = {"furniture": [], "chairs": []}

    def visit(e, parent=None, depth=0):
        lay = e.dxf.get("layer", "0")
        lay = parent if lay == "0" and parent else lay
        low, t = base_layer(lay), e.dxftype()
        if low == "be-check":
            return
        if lay.lower() in hidden:
            D["hidden"][lay] += 1
            return
        c = cat.get(low)
        if t == "INSERT":
            chair = bool(chair_rx and re.search(chair_rx, e.dxf.name, re.I))
            if chair or c in ("furniture", "chairs"):
                for one in (e.multi_insert() if e.mcount > 1 else [e]):
                    take_item(leaves(one, lay), e.dxf.name, chair or c == "chairs")
                D["count"]["chairs" if chair else c] += 1
                return
            if c == "doors":
                take_door(leaves(e, lay))
                D["count"][c] += 1
                return
            block = doc.blocks.get(e.dxf.name)
            if block is None or block.block.is_xref or depth > 8:
                D["skipped"]["XREF או בלוק חסר " + e.dxf.name] += 1
                return
            for one in (e.multi_insert() if e.mcount > 1 else [e]):
                for v in one.virtual_entities(skipped_entity_callback=lambda x, why: D["skipped"].update([x.dxftype()])):
                    visit(v, lay, depth + 1)
            return
        if t not in SHAPES:
            return
        try:
            g = line_of(e)
        except Exception:
            D["skipped"][t] += 1
            return
        if not keep(g):
            return
        if c is None:
            D["unused"][lay] += 1
            return
        D["count"][c] += 1
        if c == "doors":
            take_door([(e, lay)])
        elif c in loose:
            loose[c].append(g)
        else:
            D["lines"][c].append(g)

    for e in doc.modelspace():
        visit(e)
    for c, ls in loose.items():         # furniture drawn without blocks: touching lines are one piece
        if not ls:
            continue
        for grp in _groups(ls):
            shape, rough = footprint(grp)
            if shape is not None:
                D["items"].append({"name": "קווים", "shape": shape, "rough": rough, "chair": c == "chairs", "block": False})
    return D


def _groups(ls):
    tree, seen, out = STRtree(ls), set(), []
    for i in range(len(ls)):
        if i in seen:
            continue
        seen.add(i)
        stack, grp = [i], []
        while stack:
            j = stack.pop()
            grp.append(ls[j])
            for n in tree.query(ls[j].buffer(0.2), predicate="intersects"):
                if n not in seen:
                    seen.add(n)
                    stack.append(n)
        out.append(grp)
    return out


def footprint(ls):
    """Outline of a piece from its lines. rough=True when it is only a hull around open lines."""
    net = unary_union(ls)
    faces = unary_union(list(polygonize(net)))
    hull = net.convex_hull
    if hull.area < 1:
        return None, False
    if not faces.is_empty:
        parts = [faces] if faces.geom_type == "Polygon" else list(faces.geoms)
        solid = unary_union([Polygon(p.exterior) for p in parts])
        if net.difference(solid.buffer(1)).length < 0.15 * net.length:
            return solid, False
    return hull, True


# ---------- measuring ----------
def faces_of(D):
    """Closed areas between wall / glass / column lines, with every door opening closed."""
    ls = [g for c in ("walls", "glass", "columns") for g in D["lines"][c]]
    for d in D["doors"]:
        for end in d["ends"]:
            (x, y), (u, v) = d["hinge"], end
            n = math.dist((x, y), (u, v))
            a, b = (u - x) / n * 6, (v - y) / n * 6
            ls.append(LineString([(x - a, y - b), (u + a, v + b)]))
    return list(polygonize(unary_union(ls))) if ls else []


def depth_of(poly):
    c = list(poly.minimum_rotated_rectangle.exterior.coords)
    return min(math.dist(c[0], c[1]), math.dist(c[1], c[2]))


def route_width(free, pts, band=200.0, top=600.0):
    """Widest circle that can travel through every point, and where it gets stuck.
    Its centre stays within `band` of the route and between its ends, so a detour elsewhere does not count."""
    lane = LineString(pts).buffer(band, cap_style="flat", join_style="mitre")
    pts = [Point(p) for p in pts]

    def home(w):
        core = free.buffer(-w / 2, quad_segs=16).intersection(lane)
        parts = [g for g in getattr(core, "geoms", [core]) if g.geom_type == "Polygon" and not g.is_empty]
        return [next((g for g in parts if g.distance(p) <= slack(w, p)), None) for p in pts]

    room_at = [free.boundary.distance(p) if free.covers(p) else -1 for p in pts]
    if min(room_at) < 0:
        return 0.0, pts[room_at.index(min(room_at))]

    def slack(w, p):        # a control point need not sit exactly on the centre line
        return min(w / 2, 40)

    def ok(w):
        h = home(w)
        return h[0] is not None and all(g is h[0] for g in h)

    if not ok(1):
        return 0.0, None
    lo, hi = 1.0, top
    while hi - lo > 0.2:
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if ok(mid) else (lo, mid)
    h = home(hi + 0.5)
    where = None
    for i, g in enumerate(h):
        if g is None:
            where = pts[i]
            break
        if g is not h[0]:
            a, b = nearest_points(h[0], g)
            where = Point((a.x + b.x) / 2, (a.y + b.y) / 2)
            break
    return lo, where


def gaps_of(lines, lo=0.3, hi=6.0):
    """Wall ends that almost touch another wall: an unclosed corner."""
    if not lines:
        return []
    tree, out = STRtree(lines), []
    for i, g in enumerate(lines):
        if g.is_closed:
            continue
        for q in (g.coords[0], g.coords[-1]):
            p = Point(q)
            near = [lines[j].distance(p) for j in tree.query(p.buffer(hi)) if j != i]
            if near and lo < min(near) < hi:
                out.append(p)
    return out


def check(cfg, data=None):
    issues, M = [], {"rooms": {}, "routes": {}, "doors": [], "counts": {}}

    def add(state, i, why, at=None):
        row = {"state": state, "id": str(i), "reason": why}
        if at is not None:
            row["at"] = [round(at.x, 1), round(at.y, 1)]
        issues.append(row)

    def done(D=None):
        rank = ("fail", "missing", "review")
        issues.sort(key=lambda r: rank.index(r["state"]))
        return {"status": issues[0]["state"] if issues else "pass", "issues": issues, "measured": M,
                "source": os.path.basename(str(cfg.get("dxf", "")))}, D
    try:
        D = data or read(cfg)
    except ImportError:
        add("missing", "input", "חסרה ספריית ezdxf. python3 -m pip install ezdxf")
        return done()
    except Exception as err:
        add("missing", "input", f"השרטוט לא נקרא: {err}")
        return done()

    layers = cfg["layers"]
    items = D["items"]
    M["counts"] = {**{c: len(D["lines"][c]) for c in ("walls", "glass", "columns")}, "doors": len(D["doors"]),
                   "items": len(items), "rough_items": sum(i["rough"] for i in items)}
    M["unused_layers"] = dict(D["unused"].most_common(25))
    for c in ("walls", "glass", "columns", "doors", "furniture"):
        if c not in layers:
            add("missing", c, "לא הוגדרו שכבות. אם אין כאלה בתוכנית, לרשום רשימה ריקה")
        elif layers[c] and not D["count"][c]:
            add("missing", c, "לא נמצא אף אלמנט בשכבות שהוגדרו")
    if layers.get("doors") and D["count"]["doors"] and not D["doors"]:
        add("missing", "doors", "לא זוהתה אף קשת פתיחה")
    for name, n in D["skipped"].items():
        add("missing", "input", f"לא נקרא: {name} ({n})")
    for name, n in D["hidden"].items():
        if guess(name) or any(base_layer(name) == base_layer(x) for v in layers.values() for x in v or []):
            add("review", "input", f"שכבה כבויה לא נבדקה: {name} ({n})")
    radii = sorted(d["r"] for d in D["doors"])
    M["doors"] = [{"width": round(d["r"], 1), "at": [round(v, 1) for v in d["hinge"]]} for d in D["doors"]]

    columns = list(polygonize(unary_union(D["lines"]["columns"]))) if D["lines"]["columns"] else []
    if D["lines"]["columns"] and not columns:
        add("missing", "columns", "העמודים לא משורטטים כצורה סגורה")
    barrier = [g for c in ("walls", "glass") for g in D["lines"][c]]

    # furniture on furniture / column / wall / door
    for i, it in enumerate(items, 1):
        it["id"] = f"{it['name']} #{i}"
    if items:
        tree = STRtree([i["shape"] for i in items])
        deep = lambda a, b: a.intersection(b).buffer(-TOL / 2)
        for i, a in enumerate(items):
            for j in tree.query(a["shape"], predicate="intersects"):
                b = items[j]
                if j <= i or (a["chair"] != b["chair"]):      # a chair tucked under a table is normal
                    continue
                hit = deep(a["shape"], b["shape"])
                if hit.is_empty:
                    continue
                small, big = sorted((a["shape"], b["shape"]), key=lambda s: s.area)
                inside = big.buffer(TOL).covers(small) and small.area < 0.9 * big.area
                if inside and not (a["block"] and b["block"]):
                    continue                                  # detail lines drawn inside one piece
                state = "review" if inside or a["rough"] or b["rough"] else "fail"
                why = "פריט מונח על פריט" if inside else "ריהוט על ריהוט"
                add(state, a["id"], f"{why}: {b['id']}, {a['shape'].intersection(b['shape']).area / 100:.0f} דצמ״ר", hit.representative_point())
        for c in columns:
            for j in tree.query(c, predicate="intersects"):
                hit = deep(items[j]["shape"], c)
                if not hit.is_empty:
                    add("review" if items[j]["rough"] else "fail", items[j]["id"], "ריהוט על עמוד", hit.representative_point())
        crossed = {}
        for g in barrier:
            for j in tree.query(g, predicate="intersects"):
                hit = items[j]["shape"].buffer(-TOL).intersection(g)
                if not hit.is_empty and hit.length > 1 and j not in crossed:
                    crossed[j] = hit.representative_point()
        for j, p in crossed.items():
            add("review" if items[j]["rough"] else "fail", items[j]["id"], "ריהוט חוצה קיר או זכוכית", p)
        for n, d in enumerate(D["doors"], 1):
            for j in tree.query(d["swing"], predicate="intersects"):
                hit = deep(items[j]["shape"], d["swing"])
                if not hit.is_empty:
                    add("review" if items[j]["rough"] else "fail", f"דלת {n}", f"פתיחת הדלת חסומה: {items[j]['id']}", hit.representative_point())
    for n, d in enumerate(D["doors"], 1):
        for c in columns:
            if not d["swing"].intersection(c).buffer(-TOL / 2).is_empty:
                add("fail", f"דלת {n}", "פתיחת הדלת חסומה בעמוד", c.representative_point())
        if cfg.get("door_min_cm") and d["r"] < cfg["door_min_cm"] - 0.5:
            add("fail", f"דלת {n}", f"כנף {d['r']:.0f} ס״מ, נדרש {cfg['door_min_cm']}", Point(d["hinge"]))
        for m, o in enumerate(D["doors"][n:], n + 1):
            if not d["swing"].intersection(o["swing"]).buffer(-TOL).is_empty:
                add("review", f"דלת {n}", f"כנפיים מתנגשות עם דלת {m}", d["swing"].intersection(o["swing"]).representative_point())
    if radii and not 60 <= radii[len(radii) // 2] <= 130:
        add("review", "units", f"דלת טיפוסית יוצאת {radii[len(radii) // 2]:.0f} ס״מ. לבדוק יחידות")

    # net rooms
    faces = faces_of(D) if cfg.get("rooms") else []
    for r in cfg.get("rooms") or []:
        p = Point(r["at"])
        f = next((g for g in faces if g.contains(p)), None)
        if f is None:
            add("missing", r["id"], "החדר לא נסגר בשרטוט, אין שטח מדוד", p)
            continue
        m2, dep = f.area / 1e4, depth_of(f)
        M["rooms"][r["id"]] = {"m2": round(m2, 2), "depth_cm": round(dep, 1)}
        if r.get("area") and not r["area"][0] - .05 <= m2 <= r["area"][1] + .05:
            add("fail", r["id"], f"שטח נטו {m2:.1f} מ״ר, נדרש {r['area'][0]}-{r['area'][1]}", p)
        if r.get("min_depth") and dep < r["min_depth"] - 1:
            add("fail", r["id"], f"עומק {dep:.0f} ס״מ, נדרש {r['min_depth']}", p)
        if r.get("poly"):                                      # values typed into the review vs the drawing
            q = r["poly"] if hasattr(r["poly"], "area") else (box(*r["poly"]) if len(r["poly"]) == 4 and
                isinstance(r["poly"][0], (int, float)) else Polygon(r["poly"]))
            whole = unary_union([f, *(c for c in columns if c.distance(f) < 0.1)])   # a typed room may ignore a corner column
            shapes = [g for g in (f, whole) if g.geom_type == "Polygon"]
            off = min(Polygon(g.exterior).hausdorff_distance(Polygon(q.exterior)) for g in shapes)
            if off > 5:
                add("fail", r["id"], f"המידות שהוזנו לא תואמות לשרטוט: {q.area / 1e4:.1f} מול {m2:.1f} מ״ר, סטייה {off:.0f} ס״מ", p)

    # net passages
    if cfg.get("routes"):
        solid = [i["shape"] for i in items] + columns + [g.buffer(0.05) for g in barrier]
        xs = [c for r in cfg["routes"] for c in r["points"]]
        area = D["win"] or box(min(x for x, _ in xs), min(y for _, y in xs), max(x for x, _ in xs), max(y for _, y in xs)).buffer(1500)
        free = area.difference(unary_union([s for s in solid if s.intersects(area)]))
        for r in cfg["routes"]:
            if len(r["points"]) < 2 or not r.get("min_cm"):
                add("missing", r["id"], "למסלול נדרשות שתי נקודות ורוחב מינימלי")
                continue
            w, at = route_width(free, r["points"], r.get("band", 200))
            M["routes"][r["id"]] = {"net_cm": round(w, 1), "narrowest_at": [round(at.x, 1), round(at.y, 1)] if at else None}
            if w < r["min_cm"] - 0.5:
                add("fail", r["id"], f"מעבר נטו {w:.0f} ס״מ, נדרש {r['min_cm']}" if w else "המעבר חסום", at or Point(r["points"][0]))
    else:
        add("missing", "routes", "לא הוגדרו מסלולים, רוחב מעברים לא נבדק")
    for p in gaps_of(D["lines"]["walls"] + D["lines"]["glass"]):
        if D["win"] is None or D["win"].contains(p):
            add("review", "walls", "קצה קיר שלא נסגר", p)
    rough = M["counts"]["rough_items"]
    if rough:
        add("review", "furniture", f"{rough} פריטים נמדדו לפי מעטפת כי הקווים שלהם פתוחים")
    return done(D)


def run(cfg, base="."):
    """Used by review.py / quality.py: cfg is a dict, or a path to check.json."""
    if isinstance(cfg, str):
        path = os.path.join(base, cfg)
        with open(path, encoding="utf8") as f:
            cfg = json.load(f)
        base = os.path.dirname(path)
    cfg = dict(cfg)
    if cfg.get("dxf"):
        cfg["dxf"] = os.path.join(base, cfg["dxf"])
    return cfg


# ---------- output ----------
COLOR = {"fail": "#d02020", "missing": "#7a3fb0", "review": "#e08a00"}


def picture(report, D, cfg, out):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(16, 11), dpi=150)
    for c, col, lw in (("walls", "#222", 1), ("glass", "#3a8fc0", 1), ("columns", "#222", 1.4)):
        for g in D["lines"][c]:
            ax.plot(*g.xy, color=col, lw=lw)
    for it in D["items"]:
        for p in ([it["shape"]] if it["shape"].geom_type == "Polygon" else it["shape"].geoms):
            ax.fill(*p.exterior.xy, fc="#eadfce", ec="#9a8466", lw=.6)
    for d in D["doors"]:
        ax.fill(*d["swing"].exterior.xy, fc="#3a8f5a22", ec="#3a8f5a", lw=.6)
    for r in cfg.get("routes") or []:
        ax.plot(*zip(*r["points"]), "--", color="#2050c0", lw=1)
    for n, i in enumerate(report["issues"], 1):
        if "at" in i:
            ax.plot(*i["at"], "o", ms=20, mfc="none", mec=COLOR[i["state"]], mew=2)
            ax.annotate(str(n), i["at"], xytext=(12, 12), textcoords="offset points", color="white", weight="bold",
                        fontsize=10, bbox=dict(boxstyle="circle", fc=COLOR[i["state"]], ec="none"))
    if D["win"]:
        x0, y0, x1, y1 = D["win"].bounds
        ax.set_xlim(x0, x1), ax.set_ylim(y0, y1)
    ax.set_aspect("equal"), ax.axis("off")
    fig.savefig(out, bbox_inches="tight")


def mark(report, D, cfg, out):
    if os.path.abspath(out) == os.path.abspath(cfg["dxf"]):
        raise ValueError("לא כותבים על קובץ המקור")
    doc = _open(cfg["dxf"])
    if "PLAN-CHECK" not in doc.layers:
        doc.layers.add("PLAN-CHECK", color=1)
    m, k, (ox, oy) = doc.modelspace(), D["k"], D["origin"]
    for n, i in enumerate(report["issues"], 1):
        if "at" in i:
            at = (i["at"][0] / k + ox, i["at"][1] / k + oy)
            m.add_circle(at, 25 / k, dxfattribs={"layer": "PLAN-CHECK"})
            m.add_text(str(n), height=20 / k, dxfattribs={"layer": "PLAN-CHECK", "insert": (at[0] + 28 / k, at[1] + 10 / k)})
    doc.saveas(out)


def init(dxf, out):
    doc = _open(dxf)
    n = Counter(e.dxf.layer for e in doc.modelspace())
    b = Counter(e.dxf.name for e in doc.modelspace().query("INSERT"))
    code = doc.header.get("$INSUNITS", 0)
    cfg = {"dxf": os.path.relpath(dxf, os.path.dirname(os.path.abspath(out))),
           "units": {1: "in", 4: "mm", 5: "cm", 6: "m"}.get(code), "origin": [0, 0], "bbox": None,
           "layers": {c: [] for c in CATS}, "chair_blocks": "chair|כיסא|כסא", "door_min_cm": None, "rooms": [], "routes": []}
    for name in n:
        c = guess(name)
        if c:
            cfg["layers"][c].append(name)
    if os.path.exists(out):
        raise SystemExit(f"{out} כבר קיים")
    with open(out, "w", encoding="utf8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    print("units:", cfg["units"] or "חסר", "\nlayers:", *(f"  {a}: {c} -> {guess(a) or '-'}" for a, c in n.most_common()), sep="\n")
    print("blocks:", b.most_common(40), f"\n{out}: טיוטה לפי שמות השכבות. לאשר מול השרטוט לפני בדיקה.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--init")
    ap.add_argument("--out", default="geometry")
    a = ap.parse_args()
    if a.init:
        init(a.file, a.init)
        sys.exit()
    cfg = run(os.path.abspath(a.file))
    report, D = check(cfg)
    with open(a.out + ".json", "w", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    if D:
        picture(report, D, cfg, a.out + ".png")
        mark(report, D, cfg, a.out + "_marked.dxf")
    print(report["status"], json.dumps(report["measured"], ensure_ascii=False))
    for n, i in enumerate(report["issues"], 1):
        print(n, i["state"], i["id"], i["reason"], i.get("at", ""))
    sys.exit(int(report["status"] != "pass"))
