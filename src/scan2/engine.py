"""scan engine v2. Runs in its own low priority process, on a temporary copy only.
usage: python engine.py job.json   (writes result.json and pictures next to it)"""
import sys, os, json, time, traceback
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE] + [p for p in (os.path.join(HERE, "libs"), os.path.join(HERE, "..", "vendor")) if os.path.isdir(p)]
import logging; logging.disable(50)
from checks import *
import checks, laser, plan_eye, autorole
from ezdxf import bbox as _bb, recover
from ezdxf.math import BoundingBox

COL = {"wall": (0, 0, 0), "glass": (.6, 0, .6), "door": (0, .5, 0), "furniture": (.1, .3, .75), "column": (.25, .25, .25), "sanitary": (0, .4, .6)}
SHEETS = {"electric": "חשמל", "light": "תאורה", "ceiling": "תקרה", "finish": "רצפה וגמרים", "demolition": "הריסה"}
STRUCT = ("wall", "glass", "column")
txtrole = lambda l: autorole.layer_role(re.sub(r"^(txt|text|dim)[ _-]*(-\s*)?", "", autorole.base(l)))   # txt-elc -> electric

def to_cm(doc, given):
    """units from the header, checked against real doors (60-120 cm). Returns (k, note)"""
    head = {1: 2.54, 4: .1, 5: 1., 6: 100., 14: 10.}.get(doc.header.get("$INSUNITS", 0)); rad = []; memo = {}
    q90 = lambda e: 70 <= (e.dxf.end_angle-e.dxf.start_angle) % 360 <= 110
    def arcs(name, d=0):
        if name not in memo:
            memo[name] = []; b = doc.blocks.get(name) if name in doc.blocks else None
            if b is not None and d < 4: memo[name] = [e.dxf.radius for e in b.query("ARC") if q90(e)]+[r*abs(e.dxf.xscale) for e in b.query("INSERT") for r in arcs(e.dxf.name, d+1)]
        return memo[name]
    m = doc.modelspace(); rad = [e.dxf.radius for e in m.query("ARC") if q90(e)]
    for e in m.query("INSERT"):
        if re.search(r"door|דלת", e.dxf.name+e.dxf.layer, re.I): rad += [max(r) * abs(e.dxf.xscale) for r in [arcs(e.dxf.name)] if r]
    if given: return {"mm": .1, "cm": 1., "m": 100., "in": 2.54}[given], None
    fit = lambda k: sum(60 <= r*k <= 125 for r in rad)
    if head and (not rad or fit(head) >= .5*max(fit(k) for k in (.1, 1., 100., 2.54))): return head, None
    k = max((1., .1, 100., 2.54), key=fit) if rad else 1.; k = k if fit(k) else head or 1.
    return k, "היחידות בכותרת הקובץ לא מתאימות לגודל הדלתות. חושב לפי 1 יחידה = %g ס\"מ" % k

def find_plan(doc, k, over, near=None):
    """model space can hold many plans: take the group of walls that the user is looking at (or the largest)"""
    m = doc.modelspace(); cache = _bb.Cache(); B = []
    for e in m:
        if e.dxftype() in ("DIMENSION", "TEXT", "MTEXT", "HATCH", "LEADER", "MULTILEADER"): continue
        if autorole.layer_role(e.dxf.layer, over) not in (*STRUCT, "door"): continue
        try: b = _bb.extents([e], cache=cache, fast=True)
        except Exception: continue
        if b.has_data and (b.extmax.x-b.extmin.x)*k < 15000 and (b.extmax.y-b.extmin.y)*k < 15000: B.append((b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y))
    if not B: raise RuntimeError("לא נמצאו שכבות של קירות. לבחור שכבות ולהעביר layers")
    A = np.array(B); c = 40/k; ox, oy = A[:, 0].min()-20*c, A[:, 1].min()-20*c
    med = np.median(A, axis=0); far = lambda b: abs(b[0]-med[0])*k > 2e5 or abs(b[1]-med[1])*k > 2e5
    A = np.array([b for b in B if not far(b)]); ox, oy = A[:, 0].min()-20*c, A[:, 1].min()-20*c
    g = np.zeros((int((A[:, 3].max()-oy)/c)+20, int((A[:, 2].max()-ox)/c)+20), np.uint8)
    I = ((A-[ox, oy, ox, oy])/c).astype(int)
    for x0, y0, x1, y1 in I: cv2.rectangle(g, (x0, y0), (x1, y1), 1, 1) if (x1-x0 < 200 and y1-y0 < 200) else g.__setitem__((slice(y0, y0+1), slice(x0, x1)), 1)
    n, lab = cv2.connectedComponents(cv2.dilate(g, np.ones((3, 3), np.uint8))); L = C.defaultdict(list)
    for b, (x0, y0, x1, y1) in zip(A, I): L[int(lab[(y0+y1)//2, (x0+x1)//2]) or int(lab[y0, x0])].append(b)
    out = []
    for q in L.values():
        q = np.array(q); w = [float(q[:, 0].min()), float(q[:, 1].min()), float(q[:, 2].max()), float(q[:, 3].max())]
        if (w[2]-w[0])*k > 300 and (w[3]-w[1])*k > 300: out.append((len(q), w))
    out.sort(key=lambda t: -t[0])
    if not out: raise RuntimeError("לא נמצאה תוכנית. להעביר window")
    if near:
        d = lambda w: math.hypot(max(w[0]-near[0], 0, near[0]-w[2]), max(w[1]-near[1], 0, near[1]-w[3]))
        best = min(out, key=lambda t: (round(d(t[1])*k/200), -t[0]))
    else: best = out[0]
    return best[1], [dict(window=[round(v, 1) for v in w], objects=n) for n, w in out[:12]]

def auto_start(S, D):
    """the inside of the building, also when the shop front is drawn open: the walls are closed gradually until an inside appears"""
    c = 5.; w, h = int(S["size"][0]/c)+3, int(S["size"][1]/c)+3; g = np.zeros((h, w), np.uint8)
    for p in S["P"]:
        if role(p) in STRUCT and p.kind not in ("text", "hatch"): cv2.polylines(g, [np.round(np.array(p.pts)/c).astype(np.int32)], False, 1, 1)
    fur = np.zeros((h, w), np.uint8)
    for p in S["P"]:
        if role(p) in ("furniture", "sanitary") and p.kind not in ("text", "hatch"): cv2.polylines(fur, [np.round(np.array(p.pts)/c).astype(np.int32)], False, 1, 1)
    fur = cv2.copyMakeBorder(fur, 170, 170, 170, 170, cv2.BORDER_CONSTANT, value=0)
    pad = 170; G = cv2.copyMakeBorder(g, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0)
    pts = cv2.findNonZero(G); hull = cv2.contourArea(cv2.convexHull(pts)); last = None
    for r in (0, 60, 120, 200, 300, 450, 650, 850):
        k = max(1, int(r/c)); q = cv2.morphologyEx(cv2.max(G, fur), cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))) if r else G
        n, lab, st, _ = cv2.connectedComponentsWithStats((q == 0).astype(np.uint8), connectivity=4); out = lab[0, 0]
        env = lab != out; a = env.sum()
        if a > .5*hull and (fur[env].sum() >= .985*max(1, fur.sum())): break
    # barrier only where the outline is open: the outline of the envelope, away from drawn walls
    fac = []
    if r:
        cs, _ = cv2.findContours(env.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE); near = cv2.dilate(G, np.ones((3, 3), np.uint8))
        for q in cs:
            q = q[:, 0]; op = near[q[:, 1], q[:, 0]] == 0; run_ = []
            for (x, y), o in zip(np.vstack([q, q[:1]]), np.append(op, False)):
                if o: run_.append((x, y))
                else:
                    if len(run_) > 6: fac.append([((x_-pad)*c, (y_-pad)*c) for x_, y_ in [run_[0], *run_[5:-5:8], run_[-1]]])
                    run_ = []
        fac = [ext(f, 8) for f in fac]
    env = env[pad:pad+h, pad:pad+w]; free = (env & (g == 0)).astype(np.uint8)
    for op in S.get("openings", []): cv2.fillPoly(free, [np.round(np.array(op)/c).astype(np.int32)], 1)
    n, lab, st, _ = cv2.connectedComponentsWithStats(free, connectivity=4)
    b = 1+int(np.argmax(st[1:, 4])); dt = cv2.distanceTransform((lab == b).astype(np.uint8), cv2.DIST_L2, 5); y, x = np.unravel_index(dt.argmax(), dt.shape)
    return (x*c, y*c), fac, env
def ext(f, d):
    def e(a, b): L = math.dist(a, b) or 1; return (a[0]+(a[0]-b[0])/L*d, a[1]+(a[1]-b[1])/L*d)
    return [e(f[0], f[min(1, len(f)-1)]), *f, e(f[-1], f[-2] if len(f) > 1 else f[-1])]

def crop(S, w, m=60):
    B = box(w[0]-m, w[1]-m, w[2]+m, w[3]+m); ox, oy = w[0]-m, w[1]-m; P = []
    for p in S["P"]:
        q = p.pts
        if p.kind == "text": 
            if not B.contains(Point(q[0])): continue
        elif not LineString(q).intersects(B): continue
        n = Prim(**{a: getattr(p, a) for a in Prim.__slots__}); n.pts = [(x-ox, y-oy) for x, y in q]
        if p.kind == "arc" and p.rot: n.rot = ((p.rot[0][0]-ox, p.rot[0][1]-oy), p.rot[1], p.rot[2])
        P.append(n)
    l0 = S["loc"]; size = (w[2]-w[0]+2*m, w[3]-w[1]+2*m)
    return dict(S, P=P, W=box(0, 0, *size), size=size, loc=lambda p: (l0(p)[0]-ox, l0(p)[1]-oy)), (ox, oy)

# ---------- the sheets against each other ----------
def symbols(S):
    """every top block / closed shape on the electric and light layers: (handle, kind, name, centre, box)"""
    G = C.defaultdict(list)
    for p in S["P"]:
        if p.kind in ("text", "hatch"): continue
        e = S["tops"].get(p.handle)
        if e is None or e.dxftype() != "INSERT": continue
        r = autorole.layer_role(e.dxf.layer, laser.role.over)
        if r in ("electric", "light"): G[(p.handle, r, e.dxf.name)].append(p.pts)
    loose = [(p, np.array(p.pts).min(0), np.array(p.pts).max(0)) for p in S["P"] if p.kind != "hatch" and p.kind != "text" and S["tops"].get(p.handle) is not None and S["tops"][p.handle].dxftype() != "INSERT" and autorole.layer_role(p.layer, laser.role.over) == "electric"]
    for p in S["P"]:
        e = S["tops"].get(p.handle)
        if p.kind == "line" and len(p.pts) > 3 and math.dist(p.pts[0], p.pts[-1]) < .5 and e is not None and e.dxftype() == "LWPOLYLINE":
            r = autorole.layer_role(e.dxf.layer, laser.role.over); q = np.array(p.pts); a = q.max(0)-q.min(0)
            if r == "electric" and 10 < max(a) < 70: G[(p.handle, r, "~%dx%d:%s" % (round(min(a)), round(max(a)), "-".join(map(str, sorted(len(z.pts) for z, lo, hi in loose if z is not p and (lo > q.min(0)-2).all() and (hi < q.max(0)+2).all()))) or "0"))].append(p.pts)
    o = []
    for (h, r, n), v in G.items():
        q = np.vstack([np.array(z) for z in v]); a, b = q.min(0), q.max(0); o.append((h, r, n, ((a[0]+b[0])/2, (a[1]+b[1])/2), (*a, *b)))
    return o
def legends(S):
    """legend tables: a title with the word מקרא, rows below it. returns {role:[(text, y, x0)...], region}"""
    T = [p for p in S["P"] if p.kind == "text" and (p.text or "").strip()]; out = []
    for t in T:
        if "מקרא" not in t.text or txtrole(t.layer) not in SHEETS: continue
        r = txtrole(t.layer); x, y = t.pts[0]; h = t.h or 12
        rows = [q for q in T if q is not t and txtrole(q.layer) == r and x-40*h < q.pts[0][0] < x+12*h and y-26*h < q.pts[0][1] < y+h*.5]
        if rows: out.append((r, t, rows))
    return out
norm = lambda t: re.sub(r"[^א-תA-Za-z0-9= ]", " ", t or "")
def cross(S, Z, plan, add, over):
    """legend <-> plan <-> furniture <-> walls. plan = box of the plan inside S"""
    info = {}; syms = symbols(S); L = legends(S); inplan = [s for s in syms if plan.contains(Point(s[3]))]
    F = footprints(S); FL = [(h, g) for h, v in F.items() for g in v]; FT = STRtree([g for _, g in FL]) if FL else None
    W = [LineString(p.pts) for p in S["P"] if role(p) in STRUCT and p.kind not in ("text", "hatch")]; WT = STRtree(W) if W else None
    T = [p for p in S["P"] if p.kind == "text" and (p.text or "").strip()]
    # same symbol twice in the same place
    seen = {}
    for h, r, n, c, b in inplan:
        k = (n, *(round(v) for v in b))
        if k in seen: add("symdup", "fail", c, f"סימון {SHEETS[r]} פעמיים באותו מקום", [h, seen[k]])
        else: seen[k] = h
    for r, title, rows in L:
        x0 = min(q.pts[0][0] for q in rows)-title.h*30; x1 = title.pts[0][0]+title.h*14; y0 = min(q.pts[0][1] for q in rows)-title.h; y1 = title.pts[0][1]
        reg = box(x0, y0, x1, y1); leg = [s for s in syms if s[1] == r and reg.contains(Point(s[3])) and not plan.contains(Point(s[3]))]
        names = C.Counter(s[2] for s in inplan if s[1] == r); table = []; lh = {}
        for s in leg:
            near_ = [q for q in rows if abs(q.pts[0][1]-s[3][1]) < title.h*.75 and len(re.findall("[א-ת]", q.text)) > 4]
            tx = min(near_, key=lambda q: abs(q.pts[0][0]-s[3][0]), default=None)
            if tx is not None: row2 = [q for q in rows if q is not tx and abs(q.pts[0][0]-tx.pts[0][0]) < title.h*8 and abs(q.pts[0][1]-tx.pts[0][1]) < title.h*.95 and len(re.findall("[א-ת]", q.text)) > 4]; tx = Prim(text=" ".join(q.text for q in sorted([tx, *row2], key=lambda q: -q.pts[0][1])))
            if tx is None and s[2][0] == "~": continue
            lh.setdefault(s[2], (tx.text if tx else "", s))
        for n, (tx, s) in lh.items(): table.append(dict(symbol=tx or n, block=n, in_plan=names.get(n, 0)))
        info[SHEETS[r]] = table
        for n, (tx, s) in lh.items():
            if not names.get(n) and tx: add("legend", "review", s[3], f"במקרא {SHEETS[r]} ולא מסומן בתוכנית: {tx}", [s[0]])
        ext_ = [n for n in names if n not in lh and n[0] != "~"] if lh else []
        if ext_:
            s = [next(z for z in inplan if z[2] == n and z[1] == r) for n in ext_]; add("legend", "review", s[0][3], f"{len(ext_)} סוגי סימון בגיליון {SHEETS[r]} שלא זוהו במקרא", [z[0] for z in s]); info[SHEETS[r]+" - לא זוהו במקרא"] = [dict(block=n, in_plan=names[n], xy=[round(v) for v in z[3]]) for n, z in zip(ext_, s)]
        # heights: a call-out that repeats a legend row with another H
        for q in rows:
            m = re.findall(r"H\s*=\s*(\d{2,3})", q.text)
            if len(m) != 1 or "/" in q.text: continue
            words = {w for w in norm(q.text).split() if len(w) > 2 and not re.search(r"\d", w)}
            for t in T:
                if t in rows or txtrole(t.layer) != r or not plan.contains(Point(t.pts[0])): continue
                near_ = " ".join(u.text for u in T if u.layer == t.layer and math.dist(u.pts[0], t.pts[0]) < (t.h or 8)*4 and abs(u.pts[0][0]-t.pts[0][0]) < (t.h or 8)*14)
                m2 = re.findall(r"H\s*=\s*(\d{2,3})", near_); w2 = set(norm(t.text).split())
                if len(words) > 1 and len(words & w2) >= max(2, .75*len(words)) and len(set(m2)) == 1 and m2[0] != m[0]:
                    add("height", "review", t.pts[0], f"גובה {m2[0]} בתוכנית מול {m[0]} במקרא: {q.text.strip()}", [t.handle])
        meaning = {n: tx for n, (tx, _) in lh.items()}
        for h, r2, n, c, b in inplan:
            if r2 != r: continue
            tx = meaning.get(n, ""); P0 = Point(c)
            if r == "electric" and "שקע" in tx and "קיר" in tx and WT is not None:
                d = W[WT.nearest(P0)].distance(P0)
                in_f = FT is not None and any(FL[j][1].buffer(4).contains(P0) for j in FT.query(P0.buffer(5)))
                if d > 20: add("socket", "side" if in_f else "review", c, f"שקע קיר במרחק {d:.0f} ס\"מ מהקיר הקרוב", [h], round(d))
            if r == "electric" and "רצפה" in tx and "מתחת" in tx and FT is not None:
                j = FT.nearest(P0); d = FL[j][1].distance(P0)
                if d > 5: add("floorbox", "review", c, f"קופסת רצפה לא מתחת לריהוט, הפריט הקרוב במרחק {d:.0f} ס\"מ", [h], round(d))
    # light or electric point inside a solid column / through a door swing
    for h, r, n, c, b in inplan:
        for d in Z["doors_"]:
            if r == "electric" and d[3].buffer(-3).contains(Point(c)) and "שקע" in str([t for t in info.get("חשמל", []) if t["block"] == n]): add("doorelc", "review", c, "נקודת חשמל בתוך תנועת הדלת", [h, d[0]])
    if any(s[1] == "electric" for s in inplan) and not any(l[0] == "electric" for l in L): info["חשמל"] = "אין מקרא שזוהה, לא נבדק מול מקרא"
    if any(s[1] == "light" for s in inplan) and not any(l[0] == "light" for l in L): info["תאורה"] = "אין מקרא שזוהה, לא נבדק מול מקרא"
    zero = [p for p in T if plan.contains(Point(p.pts[0])) and re.fullmatch(r"\s*[+-]?0\.00\s*", p.text) and txtrole(p.layer) in ("electric", "light") and role(p) == "note"]
    if len(zero) > 3: add("placeholder", "review", zero[0].pts[0], f"הערך 0.00 מופיע ליד {len(zero)} נקודות בגיליון {SHEETS[txtrole(zero[0].layer)]}. לוודא שזו לא כמות שלא מולאה", [zero[0].handle])
    return info

# ---------- pictures ----------
def heat(S, R, k=.62):
    d = 2*R["d"]; F = R["floor"]; cl = np.zeros(d.shape, np.uint8)
    for t in (20, 40, 60, 75, 90, 105, 120, 130, 150):
        dt = cv2.distanceTransform((d < t).astype(np.uint8), cv2.DIST_L2, 5); cl[(dt <= t/2) & F] = t
    im = np.full((*d.shape, 3), 255, np.uint8)
    for t, c in ((0, (151, 151, 255)), (60, (151, 186, 255)), (90, (151, 230, 255)), (130, (194, 237, 204)), (150, (227, 245, 227))): im[F & (cl >= t)] = c
    w, h = int(S["size"][0]), int(S["size"][1]); im = cv2.flip(im[:h, :w], 0); px = 1800; s = px/w
    a = cv2.resize(im, (px, max(1, int(h*s))), interpolation=cv2.INTER_AREA)
    return render(S, win=(0, 0, w, h), px=px, back=a, layers=lambda p: p.kind != "text" and role(p) in COL, color=lambda p: COL[role(p)], ruler=False), s

def main(job):
    t0 = time.time(); D = os.path.dirname(os.path.abspath(job)); J = json.load(open(job, encoding="utf8")); st = lambda s: json.dump({"stage": s, "t": round(time.time()-t0)}, open(os.path.join(D, "stage.json"), "w", encoding="utf8"), ensure_ascii=False)
    st("קורא את העותק"); over = {k.lower(): v for k, v in (J.get("layers") or {}).items()}
    try: doc = ezdxf.readfile(J["dxf"])
    except Exception: doc, _ = recover.readfile(J["dxf"])
    fixed = os.path.join(D, "clean.dxf"); 
    notes = []; k, n = to_cm(doc, J.get("units")); notes += [n] if n else []
    if J.get("window"): w = J["window"]; w = [min(w[0], w[2]), min(w[1], w[3]), max(w[0], w[2]), max(w[1], w[3])]; plans = []
    else: w, plans = find_plan(doc, k, over, J.get("near"))
    laser.role = R_ = autorole.Roles(over); mg = max(900, .28*max(w[2]-w[0], w[3]-w[1])*k)/k; big = (w[0]-mg, w[1]-mg, w[2]+mg, w[3]+mg)
    SB = plan_eye.load(doc, big, k); doc = SB["doc"] = None; pw = [v*k for v in (w[0]-big[0], w[1]-big[1], w[2]-big[0], w[3]-big[1])]; S, off = crop(SB, pw)
    st("מודד בלייזר")
    checks.CHAIRS = re.compile(J.get("chairs") or r"chair|כיסא|כסא|F-chair|rectang|C75E918BC", re.I); checks.TABLES = re.compile(r"מלבן|קו|table|שולחן|LINE|עיגול", re.I)
    checks.AISLE = 110; checks.GROUP = re.compile(J.get("lounge") or r"oslo|mutto|sofa|armchair|lounge|ספה|כורס|R96|A.Cd18ef3ba|F-krs|r table|YY", re.I)
    checks.SKIPDIM = lambda l: txtrole(l) in ("electric", "light", "ceiling", "finish", "ac")
    S["openings"] = []; start, fac, env = auto_start(S, None)
    if J.get("start"): start = S["loc"](J["start"])
    Z = checks.run(S, start, J.get("min_passage") or 90, fac); R = Z["R"]
    # doors can turn the largest room into part of the floor only now; if the floor is tiny, start from the largest one with doors open
    if R["floor"].sum() < .3*env.sum()*25:
        s2, _, _ = auto_start(S, None)
        if math.dist(s2, start) > 20: Z2 = checks.run(S, s2, J.get("min_passage") or 90, fac); Z, R = (Z2, Z2["R"]) if Z2["R"]["floor"].sum() > R["floor"].sum() else (Z, R)
    I = Z["issues"]; st("משווה בין הגיליונות")
    dr = []
    for p in S["P"]:
        if role(p) == "door" and p.kind == "arc" and p.rot and 50 <= p.h <= 160: dr.append((p.handle, p.h, p.rot[0], Polygon([p.rot[0], *p.pts]).buffer(0)))
    X = []; addx = lambda kind, state, at, why, ids, val=None: X.append(dict(reason="השקע בתוך ריהוט, כמו דלפק" if state == "side" else None, kind=kind, state=state, at=[at[0]-off[0], at[1]-off[1]], why=why, ids=sorted(set(ids)), val=val))
    ZB = dict(doors_=[(h, r, c, Polygon([(x+off[0], y+off[1]) for x, y in g.exterior.coords])) for h, r, c, g in dr if g.geom_type == "Polygon"])
    info = cross(SB, ZB, box(*pw), addx, over); I += X
    # many identical questions -> one line
    G = C.defaultdict(list)
    for i in I: G[(i["kind"], i["state"], "" if i["kind"] == "dimloose" else re.sub(r"[\d.]+", "#", i["why"]))].append(i)
    out = []
    for (kd, stt, _), v in G.items():
        if kd == "dimloose" and len(v) > 4: a = dict(v[0]); a["why"] = f"{len(v)} מידות שהקצה שלהן לא יושב על קו"; a["also"] = [z["at"] for z in v[1:]]; out.append(a)
        else: out += v
    order = dict(overlap=0, wall=1, door=2, passage=3, dimtext=4, symdup=5, floorbox=6, socket=6, height=6, doorelc=6, legend=7, placeholder=7, dimloose=8, dimdup=8, text=8, set=9)
    out.sort(key=lambda i: ({"fail": 0, "review": 1, "side": 2, "note": 3}[i["state"]], order.get(i["kind"], 9), i["val"] if i["kind"] == "passage" else 0))
    inv = lambda p: [round((p[0]+off[0])/k+big[0], 2), round((p[1]+off[1])/k+big[1], 2)]
    for n, i in enumerate(out, 1):
        i["n"] = n; i["xy"] = i["at"]; i["at"] = inv(i["at"]); i["val"] = None if i["val"] is None else float(i["val"])
        i["ents"] = {}
        for h in i["ids"][:4]:
            e = S["tops"].get(h)
            if e is not None and e.dxftype() == "INSERT": i["ents"][h] = [round(e.dxf.insert.x, 3), round(e.dxf.insert.y, 3)]
        i.pop("ends", None) if i["kind"] != "passage" else i.__setitem__("ends", [list(map(float, e)) for e in i.get("ends", [])])
    st("מצייר תמונות"); pics = {}; im, s = heat(S, R); H = im.shape[0]; imwrite(os.path.join(D, "heat.png"), im); pics["heat"] = "heat.png"
    vis = lambda p: role(p) in COL or p.kind == "text" and autorole.txt_layout(p.layer)
    sw, sh = S["size"]; nx = max(1, round(sw/1150)); ny = max(1, round(sh/1150)); tiles = []
    render(S, os.path.join(D, "whole_layout.jpg"), px=1700, layers=vis, color=lambda p: COL.get(role(p), (.5, 0, .2)))
    for r in range(ny):
        for c in range(nx):
            q = (c*sw/nx-60, sh-(r+1)*sh/ny-60, (c+1)*sw/nx+60, sh-r*sh/ny+60); nm = f"tile_{r+1}_{c+1}"
            render(S, os.path.join(D, nm+".jpg"), win=q, px=1300, layers=vis, color=lambda p: COL.get(role(p), (.5, 0, .2))); tiles.append(nm)
    eye = [dict(id="whole_layout", what="כל תוכנית ההעמדה")]+[dict(id=t, what="אזור בהעמדה, שורה %s טור %s" % tuple(t.split("_")[1:])) for t in tiles]
    for r_, he in SHEETS.items():
        mine = lambda p, r_=r_: (role(p) == r_ if p.kind != "text" else txtrole(p.layer) == r_) or role(p) == "note" and txtrole(p.layer) == r_ and p.block not in ("DIMENSION",)
        cnt = sum(1 for p in SB["P"] if p.kind != "hatch" and mine(p))
        if cnt < 25: continue
        g = [0, 0, *SB["size"]]; xs = [q for p in SB["P"] if mine(p) and p.kind != "hatch" for q in p.pts if pw[0]-mg*k*.9 < q[0] < pw[2]+mg*k*.9 and pw[1]-mg*k*.9 < q[1] < pw[3]+mg*k*.9]
        a = np.array(xs); q = (min(pw[0], a[:, 0].min())-20, min(pw[1], a[:, 1].min())-20, max(pw[2], a[:, 0].max())+20, max(pw[3], a[:, 1].max())+20)
        render(SB, os.path.join(D, f"sheet_{r_}.jpg"), win=q, px=2200, layers=lambda p: mine(p) or p.kind != "text" and role(p) in COL, color=lambda p: (.85, 0, 0) if mine(p) else (.72, .72, .72), ruler=False); eye.append(dict(id=f"sheet_{r_}", what=f"גיליון {he} על רקע ההעמדה"))
    # close-up of every finding that will be judged
    jud = [i for i in out if i["state"] in ("fail", "review")]
    for a in range(0, len(jud), 9):
        cells = []
        for i in jud[a:a+9]:
            x, y = i["xy"]; q = 170 if i["kind"] != "legend" else 260; sh_ = i["kind"] in ("symdup", "floorbox", "socket", "height", "doorelc", "legend", "placeholder"); Q, (dx, dy) = (SB, off) if sh_ else (S, (0, 0)); hl = set(i["ids"])
            c = render(Q, win=(x+dx-q, y+dy-q, x+dx+q, y+dy+q), px=520, layers=lambda p: p.kind != "hatch" and (role(p) in COL or p.handle in hl or sh_ and (role(p) in ("electric", "light") or p.kind == "text") or i["kind"][:3] == "dim" and p.layer.lower().startswith("dim") or p.kind == "text" and autorole.txt_layout(p.layer)), color=lambda p: (.85, 0, 0) if p.handle in hl else COL.get(role(p), (.55, .3, .1)), ruler=False)
            c = cv2.resize(c, (520, 520)) if c.shape[0] != 520 else c
            if i.get("ends"): A, B = [(int((e[0]-x+q)/(2*q)*520), int(520-(e[1]-y+q)/(2*q)*520)) for e in i["ends"]]; cv2.line(c, A, B, (0, 0, 220), 3)
            else: cv2.circle(c, (260, 260), 46, (0, 140, 255), 2)
            cv2.rectangle(c, (0, 0), (74, 34), (0, 0, 190), -1); cv2.putText(c, str(i["n"]), (8, 26), 0, .85, (255, 255, 255), 2); cells.append(cv2.copyMakeBorder(c, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=(120, 120, 120)))
        while len(cells) % 3: cells.append(np.full_like(cells[0], 255))
        imwrite(os.path.join(D, f"findings_{a//9+1}.jpg"), np.vstack([np.hstack(cells[r:r+3]) for r in range(0, len(cells), 3)]))
    res = dict(findings=out, eye=eye, finding_pages=(len(jud)+8)//9, plan_window=[round(v, 1) for v in w], other_plans=plans, k=k, notes=notes, scale=s, height=H,
        quantities=info, doors=[dict(at=inv(x[0]), width_cm=x[2]) for x in S["doorw"]], dims_checked=Z["n_dims"], floor_m2=round(float(R["floor"].sum())/1e4, 1), closed_rooms_m2=[[round(float(a), 1), *inv((x, y))] for a, x, y in R["left"]],
        layers={c: sorted({p.layer for p in S["P"] if p.kind != "text" and role(p) == c}) for c in (*COL, "electric", "light", "ceiling")}, unknown_layers={a: b for a, b in Z["unknown"].most_common(25)}, unread=dict(SB["lost"]), size_guard=len(checks.LOST), seconds=round(time.time()-t0))
    tmp = os.path.join(D, "result.tmp"); json.dump(res, open(tmp, "w", encoding="utf8"), ensure_ascii=False, default=float); os.replace(tmp, os.path.join(D, "result.json")); st("מוכן")
    try: os.remove(J["dxf"])
    except OSError: pass
if __name__ == "__main__":
    try: main(sys.argv[1])
    except Exception as e:
        json.dump({"error": str(e) or type(e).__name__, "trace": traceback.format_exc()[-1500:]}, open(os.path.join(os.path.dirname(os.path.abspath(sys.argv[1])), "error.json"), "w", encoding="utf8"), ensure_ascii=False); raise
