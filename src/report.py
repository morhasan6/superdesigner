"""the result of a scan: lists + one marked picture"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NOT_CHECKED = ["קווים שלא יושבים על האתר עצמו: אין השוואה למדידה", "התנגשויות בגובה (ארון מול תקרה, גוף תאורה מול מדף)", "תקנות נגישות, כבאות ורישוי: רק יועץ מאשר"]


def build(R, J, meta):
    V, real, ask, side, left = J["verdicts"], [], [], [], []
    for i in R["findings"]:
        v = V.get(str(i["n"]))
        d = {"n": i["n"], "what": i["why"], "at": i["at"], "xy": i["xy"]}
        if i["state"] in ("side", "note"):
            side.append(i["n"])
        elif not v:
            left.append(i["n"])
        elif v["verdict"] == "rejected":
            side.append(i["n"])
        else:
            d["checked"] = v["reason"]
            (real if v["verdict"] == "real" else ask).append(d)
    for k, e in enumerate(J["eye"], 1):
        d = {"n": f"ע{k}", "what": e["what"], "picture": e.get("picture"), "xy": e.get("at"), "by": "עין"}
        pic = str(e.get("picture") or "")
        if pic.startswith("sheet_"):
            d["xy"] = None                      # sheet pictures have no ruler
        (real if e.get("sure") else ask).append(d)
    miss = [e["id"] for e in R["eye"] if e["id"] not in J["looked"]]
    nc = list(NOT_CHECKED)
    if R["unread"]:
        nc.insert(0, "אובייקטים שלא נקראו: " + ", ".join(f"{k} ({n})" for k, n in R["unread"].items()))
    if R["unknown_layers"]:
        nc.insert(0, "שכבות שלא זוהו: " + ", ".join(list(R["unknown_layers"])[:12]))
    for s in ("חשמל", "תאורה"):
        if isinstance(R["quantities"].get(s), str):
            nc.insert(0, f"{s}: {R['quantities'][s]}")
    if miss:
        nc.insert(0, "תמונות שלא נצפו בעין: " + ", ".join(miss))
    return {"drawing": meta.get("drawing"), "snapshot_time": meta.get("taken"), "read_from": meta.get("read_from"), "scan_seconds": R["seconds"],
            "real": real, "ask": ask, "aside_count": len(side), "not_judged": left, "not_looked": miss, "not_checked": nc,
            "quantities": R["quantities"], "notes": R["notes"]}


def draw(R, rep, meta, heat, out):
    for p in (os.path.join(HERE, "vendor"), os.path.join(HERE, "scan2", "libs")):
        if os.path.isdir(p) and p not in sys.path:
            sys.path.append(p)
    from PIL import Image, ImageDraw, ImageFont
    try:
        from bidi.algorithm import get_display
    except ImportError:
        get_display = lambda t: t

    def font(z, bold=False):
        for f in (os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", "arialbd.ttf" if bold else "arial.ttf"),
                  "/usr/share/fonts/truetype/liberation/LiberationSans-%s.ttf" % ("Bold" if bold else "Regular"), "DejaVuSans.ttf"):
            try:
                return ImageFont.truetype(f, z, layout_engine=ImageFont.Layout.BASIC)
            except OSError:
                pass
        return ImageFont.load_default()

    im = Image.open(heat).convert("RGB")
    W, H = im.size
    D0 = ImageDraw.Draw(im)
    s = R["scale"]
    rows = [(f["n"], f["what"] + (f" ({f['changed_since']})" if f.get("changed_since") else ""), (190, 0, 0)) for f in rep["real"]]
    rows += [(f["n"], "לשאול את המעצבת: " + f["what"], (200, 110, 0)) for f in rep["ask"]]
    for f, col in [(f, (190, 0, 0)) for f in rep["real"]] + [(f, (200, 110, 0)) for f in rep["ask"]]:
        if not f.get("xy"):
            continue
        x, y = f["xy"][0] * s, H - f["xy"][1] * s
        D0.ellipse((x-19, y-19, x+19, y+19), fill=col, outline=(255, 255, 255), width=2)
        t = str(f["n"])
        t = t[1:] + t[0] if t[0] == "ע" else t
        D0.text((x, y), t, font=font(21, True), fill=(255, 255, 255), anchor="mm")

    def wrap(t, f, w):
        lines, cur = [], ""
        for q in t.split():
            if D0.textlength(cur + " " + q, font=f) > w and cur:
                lines.append(cur)
                cur = q
            else:
                cur = (cur + " " + q).strip()
        return lines + [cur]

    f1, f2 = font(27), font(27, True)
    body = [(n, wrap(t, f1, W-150), c) for n, t, c in rows]
    foot = wrap("לא נבדק: " + ". ".join(rep["not_checked"]), font(22), W-70)
    top, bot = 125, 50 + sum(len(b[1])*36+8 for b in body) + 70 + len(foot)*30 + 30
    pg = Image.new("RGB", (W, H+top+bot), (255, 255, 255))
    pg.paste(im, (0, top))
    D = ImageDraw.Draw(pg)

    def rt(t, x, y, f, col=(30, 30, 30)):
        d = get_display(t, base_dir="R")
        D.text((x, y), d, font=f, fill=col, anchor="ra")

    rt("בדיקת תוכנית: " + os.path.splitext(meta.get("drawing") or "")[0], W-30, 22, font(38, True))
    rt(f"צילום מצב מהשעה {meta.get('taken', '')}. מידות בס\"מ. ממצאים לבדיקה של המעצבת.", W-30, 76, font(25), (90, 90, 90))
    y = H+top+30
    if not rows:
        rt("לא נמצאו ממצאים שעברו את הבדיקה השנייה.", W-30, y, f1)
        y += 44
    for n, ls, c in body:
        rt(f"{n}", W-30, y, f2, c)
        for ln in ls:
            rt(ln, W-95, y, f1)
            y += 36
        y += 8
    x = W-30
    for col, t in (((255, 151, 151), "עד 60"), ((255, 186, 151), "60 עד 90"), ((255, 230, 151), "90 עד 130"), ((204, 237, 194), "130 עד 150"), ((227, 245, 227), "מעל 150")):
        D.rectangle((x-34, y+14, x, y+40), fill=col)
        rt(t, x-44, y+12, font(24))
        x -= 90 + D.textlength(t, font=font(24))
    y += 66
    for ln in foot:
        rt(ln, W-30, y, font(22), (90, 90, 90))
        y += 30
    pg.save(out, quality=88)
