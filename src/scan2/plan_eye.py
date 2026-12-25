"""plan_eye - reads a plan the way a person does (layer by layer, area by area) and measures it with a ruler.
Never writes to the source. Units inside: cm. States: ok / fail / review / missing (= not checked, never OK)."""
import math, re, json, collections as C
import numpy as np, cv2, ezdxf
from ezdxf import path as ezpath
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union, polygonize

# ---------- Hebrew ----------
SI = dict(zip("tcdsvuzjyhfknbxgpmera,iol;.", "אבגדהוזחטיכלמנסעפצקרשתןםךףץ"))
HEBFONT = re.compile(r"gil|sivan|techno|mirym|miryl|hebtxt|^heb|oron|narkis|david|frank|miriam", re.I)
def _dos(s):
    try: b = s.encode("cp1252", "surrogateescape")
    except Exception:
        b = bytes((ord(c) if ord(c) < 256 else c.encode("cp1252", "replace")[0]) for c in s)
    return "".join(chr(0x5D0 + x - 0x80) if 0x80 <= x <= 0x9A else bytes([x]).decode("cp1252", "replace") for x in b)
def _flip_runs(s):           # digits/latin are typed mirrored inside backward text
    out = []
    for run in re.findall(r"[א-ת\s\"'()/,.:;*]+|[^א-ת\s]+(?:\s+[^א-ת\s]+)*", s):
        out.append(run if re.search(r"[א-ת]", run) or not re.search(r"[A-Za-z0-9]", run) else run[::-1])
    return "".join(out)
def decode(s, font, backward):
    if re.search(r"[א-ת]", s): return s
    if any(0x80 <= ord(c) <= 0x9F or c in "€‚ƒ„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š" for c in s): return _dos(s) if backward else _flip_runs(_dos(s)[::-1])
    if not HEBFONT.search(font or ""): return s
    t = "".join("'" if c == "w" else "/" if c == "q" else SI.get(c, c) for c in s)
    t = re.sub(r"ת(?=\d)|(?<=\d)ת(?=\d)", ",", t) if re.search(r"\d,\d", s) else t
    t = re.sub(r"(?<=\d)ץ(?=\d)", ".", t)
    return _flip_runs(t) if backward else t

# ---------- reading ----------
class Prim:
    __slots__ = "chain kind layer pts text h rot handle block closed top color".split()
    def __init__(s, **k):
        for a in s.__slots__: setattr(s, a, k.get(a))

def load(path, win, k=1.0):
    """every simple element of the window, exploded, with its real layer and the top element it belongs to"""
    doc = ezdxf.readfile(path) if isinstance(path, str) else path; m = doc.modelspace(); P, lost, tops = [], C.Counter(), {}
    ox, oy = win[0], win[1]; W = box(0, 0, (win[2]-win[0])*k, (win[3]-win[1])*k)
    loc = lambda p: ((p[0]-ox)*k, (p[1]-oy)*k)
    sty = {s.dxf.name.lower(): (s.dxf.font, bool((s.dxf.get("generation_flags", 0) or 0) & 2)) for s in doc.styles}
    def emit(e, lay, top, blk, dep, ch=''):
        t = e.dxftype(); l = e.dxf.get("layer", "0"); l = lay if l == "0" and lay else l
        if t == "INSERT":
            for a in e.attribs: emit(a, l, top, blk, dep, ch)
            if dep > 9: lost["nested"] += 1; return
            for one in (e.multi_insert() if e.mcount > 1 else [e]):
                for v in one.virtual_entities(skipped_entity_callback=lambda x, w: lost.update([x.dxftype()])):
                    emit(v, l, top, e.dxf.name if dep == 0 else blk, dep+1, ch+'|'+e.dxf.name)
            return
        if t in ("TEXT", "ATTRIB", "ATTDEF", "MTEXT"):
            if t == "ATTDEF" and dep: return
            f, bw = sty.get(e.dxf.get("style", "Standard").lower(), ("", False))
            if t == "MTEXT": raw = e.plain_text(); h = e.dxf.char_height
            else: raw = e.dxf.tag if t == "ATTDEF" else e.dxf.text; h = e.dxf.height; bw = bool(e.dxf.get("text_generation_flag", 0) & 2)
            from ezdxf import bbox as bb
            rot = e.dxf.get("rotation", 0)
            if t == "MTEXT" and e.dxf.hasattr("text_direction"): v = e.dxf.text_direction; rot = math.degrees(math.atan2(v.y, v.x))
            swap = False; bw0 = bw
            if e.dxf.hasattr("extrusion") and e.dxf.extrusion.z < 0 and bw: rot += 180; bw = False; swap = True       # mirrored twice = reads normally
            if t != "MTEXT" and e.dxf.get("text_generation_flag", 0) & 4: rot += 180; bw_ = not bw
            else: bw_ = bw
            p = loc(e.dxf.insert); al = e.dxf.get("halign", 0) if t != "MTEXT" else -e.dxf.attachment_point
            if t != "MTEXT" and (al or e.dxf.get("valign", 0)) and e.dxf.hasattr("align_point") and al not in (3, 5): p = loc(e.dxf.align_point)
            if t != "MTEXT" and e.dxf.hasattr("extrusion") and e.dxf.extrusion.z < 0: p = loc(e.ocs().to_wcs(e.dxf.align_point if (al or e.dxf.get("valign", 0)) and e.dxf.hasattr("align_point") and al not in (3, 5) else e.dxf.insert)); rot = 180-rot
            if swap: al = {-1: -3, -3: -1, -4: -6, -6: -4, -7: -9, -9: -7, 0: 2, 2: 0}.get(al, al)
            if W.contains(Point(p)): P.append(Prim(chain=ch, kind="text", layer=l, pts=[p], text=decode(raw, f, bw0), h=h*k, rot=rot, handle=top, block=blk, closed=(al, bw_)))
            return
        if t in ("DIMENSION", "LEADER", "MULTILEADER", "MLEADER"):
            try: vs = list(e.virtual_entities())
            except Exception: lost[t] += 1; return
            if not vs: lost[t+" empty"] += 1
            for v in vs: emit(v, l, top, t, dep+1, ch)
            return
        if t == "HATCH":
            try:
                for pth in ezpath.from_hatch(e):
                    q = [loc(v) for v in pth.flattening(1)]
                    if len(q) > 2: P.append(Prim(chain=ch, kind="hatch", layer=l, pts=q, text=e.dxf.pattern_name, handle=top, block=blk, closed=True, h=e.dxf.solid_fill, color=e.dxf.color))
            except Exception: lost[t] += 1
            return
        if t in ("POINT",): return
        try: q = [loc(v) for v in ezpath.make_path(e).flattening(0.3)]
        except Exception: lost[t] += 1; return
        if len(q) < 2 or not LineString(q).intersects(W): return
        P.append(Prim(chain=ch, kind={"ARC": "arc", "CIRCLE": "circle"}.get(t, "line"), layer=l, pts=q, handle=top, block=blk, color=e.dxf.color,
                      closed=bool(getattr(e, "closed", False) or getattr(e, "is_closed", False) or t == "CIRCLE"),
                      h=(e.dxf.radius*k if t in ("ARC", "CIRCLE") else None),
                      rot=((loc(e.ocs().to_wcs(e.dxf.center)), e.dxf.start_angle, e.dxf.end_angle) if t == "ARC" else None)))
        if P[-1].closed and P[-1].pts[0] != P[-1].pts[-1]: P[-1].pts.append(P[-1].pts[0])
    for e in m:
        tops[e.dxf.handle] = e
        n = len(P); emit(e, None, e.dxf.handle, None, 0)
    keep = {p.handle for p in P}; x0, y0 = win[0]-1e3/k, win[1]-1e3/k; tops = {h: e for h, e in tops.items() if h in keep or e.dxftype() == "DIMENSION"}
    return dict(doc=doc, P=P, lost=lost, W=W, size=W.bounds[2:], tops=tops, loc=loc)

# ---------- looking ----------
PAL = {"wall": (.1, .1, .1), "col": (.75, 0, .5), "door": (0, .5, 0), "furn": (.1, .3, .8), "new": (.8, .3, 0), "text": (.45, 0, .45), "dim": (.55, .55, .55)}
def _font(size):
    from PIL import ImageFont
    import os
    for f in (os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "arial.ttf"), "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        try: return ImageFont.truetype(f, max(6, int(size)), layout_engine=ImageFont.Layout.BASIC)
        except OSError: pass
    return ImageFont.load_default()
def heb(t):
    from bidi.algorithm import get_display
    return get_display(t)
def render(S, out=None, win=None, px=1600, layers=None, color=None, textmin=0, ruler=True, back=None):
    """picture drawn straight from the file. colours are (r,g,b) 0..1. returns a BGR array"""
    from PIL import Image, ImageDraw
    x0, y0, x1, y1 = win or (0, 0, *S["size"]); s = px/(x1-x0); H = max(1, int((y1-y0)*s)); im = np.full((H, px, 3), 255, np.uint8) if back is None else back.copy(); txt = []
    for p in S["P"]:
        if p.kind == "hatch" or (layers is not None and not layers(p)): continue
        col = (color(p) if color else (0, 0, 0)) or (0, 0, 0)
        if p.kind == "text":
            if x0 <= p.pts[0][0] <= x1 and y0 <= p.pts[0][1] <= y1 and (p.h or 0)*s >= max(5, textmin): txt.append((p, col))
            continue
        q = np.array(p.pts, float)
        if q[:, 0].max() < x0 or q[:, 0].min() > x1 or q[:, 1].max() < y0 or q[:, 1].min() > y1: continue
        q = np.stack([(q[:, 0]-x0)*s, H-(q[:, 1]-y0)*s], 1); q = np.clip(q, -20000, 20000)
        cv2.polylines(im, [np.round(q*16).astype(np.int32)], False, tuple(int(255*v) for v in col[::-1]), 1, cv2.LINE_AA, 4)
    pil = Image.fromarray(im[..., ::-1]); D = ImageDraw.Draw(pil)
    for p, col in txt:
        X, Y = (p.pts[0][0]-x0)*s, H-(p.pts[0][1]-y0)*s; f = _font(p.h*s*1.3); al, rtl = p.closed; rot = (p.rot or 0) % 360; rot, al = ((rot+180) % 360, {-1: -3, -4: -6, -7: -9, -3: -1, -6: -4, -9: -7}.get(al, al)) if p.block == "MULTILEADER" and 91 < rot < 269 else (rot, al); c = tuple(int(255*v) for v in col)
        for i, ln in enumerate((p.text or "").split("\n")):
            if not ln.strip(): continue
            d = heb(ln); w = D.textlength(d, font=f); h = p.h*s*1.3
            dx = {1: -w/2, 4: -w/2, 2: -w, -2: -w/2, -5: -w/2, -8: -w/2, -3: -w, -6: -w, -9: -w}.get(al, 0)
            if rtl: dx = {0: -w, 2: 0, -1: -w, -4: -w, -7: -w, -3: 0}.get(al, dx)
            dy = (0 if al in (-1, -2, -3) else -h)+i*p.h*s*1.6
            if rot < 2 or rot > 358: D.text((X+dx, Y+dy), d, font=f, fill=c)
            else:
                m = int(max(w, h)*2.2)+8; t = Image.new("L", (m, m), 0); ImageDraw.Draw(t).text((m/2+dx, m/2+dy), d, font=f, fill=255); t = t.rotate(rot, resample=Image.BICUBIC, center=(m/2, m/2)); pil.paste(c, (int(X-m/2), int(Y-m/2)), t)
    if ruler:
        f = _font(12); st = 100 if x1-x0 < 1500 else 500
        for v in range(int(math.ceil(x0/st))*st, int(x1), st): X = (v-x0)*s; D.line((X, 0, X, 8), fill=(200, 0, 0)); D.text((X+2, 6), str(v), font=f, fill=(200, 0, 0))
        for v in range(int(math.ceil(y0/st))*st, int(y1), st): Y = H-(v-y0)*s; D.line((0, Y, 8, Y), fill=(200, 0, 0)); D.text((10, Y-7), str(v), font=f, fill=(200, 0, 0))
    im = np.array(pil)[..., ::-1].copy()
    if out: imwrite(out, im)
    return im
def imwrite(path, im):                  # cv2.imwrite fails on Hebrew paths in Windows
    ok, b = cv2.imencode(".png" if str(path).lower().endswith("png") else ".jpg", im, [] if str(path).lower().endswith("png") else [cv2.IMWRITE_JPEG_QUALITY, 88])
    with open(path, "wb") as f: f.write(b.tobytes())
