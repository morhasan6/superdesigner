"""which drawing layer is what: by layer name, then by block name. the user can override per drawing."""
import re, collections as C
CATS = ["wall", "glass", "column", "door", "furniture", "sanitary", "electric", "light", "ceiling", "ac", "pipes", "demolition", "finish", "above", "note"]
RULES = [
 ("note", r"^dim|^txt|text|^tr_|defpoints|anot|טקסט|gilayon|^d-txt|noprint|^symbols?$|section|mabat|^\d+$|^cuts$|z770|z010t|color|fill|f810|^k-(dim|dashed)"),
 ("demolition", r"harisa|demol|^binuy|הריס"),
 ("sanitary", r"sanit|סניטר|toilet|a520|כלים סנ"),
 ("electric", r"elc|elec|חשמל|safety|תקשורת"),
 ("light", r"light|תאור"),
 ("ceiling", r"ceil|תקרה|tikra|lam$"),
 ("ac", r"^ac$|מזג|hvac|air"),
 ("pipes", r"צינור|pipe|ביוב|ניקוז"),
 ("above", r"hide|above|קורה|beam"),
 ("finish", r"^hatch|hatch$|hacht|floor|ריצוף|^be-|cladding|חיפוי|mekdamet"),
 ("door", r"door|דלת|a300|a314a"),
 ("glass", r"glass|galss|window|חלון|זכוכית|ויטר|windoor"),
 ("column", r"עמוד|column|^col|s280"),
 ("wall", r"wall|^wal$|קיר|bniya|a210|a230|a240|a340|a214|a314|z000|partition|מחיצ"),
 ("furniture", r"furn|ריהוט|רהיט|kitchen|מטבח|ארון|01-line|chair|table|שיש|^2412"),
]
PEOPLE = re.compile(r"girl|people|person|אנשים", re.I)
base = lambda l: re.split(r"[|$]", l or "")[-1].strip().lower()
def layer_role(l, over=None):
    if over:
        for k in (l, l.lower(), base(l)):
            if k in over: return over[k]
    b = base(l); b2 = (l or "").lower().replace("|", " ")
    for r, x in RULES:
        if re.search(x, b): return r
    for r, x in RULES[1:]:
        if re.search(x, b2): return r
    return "unknown"
class Roles:
    def __init__(s, over=None): s.over = {k.lower(): v for k, v in (over or {}).items()}; s.memo = {}
    def __call__(s, p):
        if p.kind == "text" or p.block in ("DIMENSION", "LEADER", "MULTILEADER"): return "note"
        k = (p.layer, p.chain); r = s.memo.get(k)
        if r is None:
            ch = p.chain or ""; r = layer_role(p.layer, s.over)
            if PEOPLE.search(ch): r = "person"
            elif "ארון" in ch and "דלת" in ch: r = "cabinet door"
            elif re.search(r"(^|\|)N?DOOR|glass_door|DELET|דלת", ch, re.I) and r not in ("note", "electric", "light"): r = "door"
            s.memo[k] = r
        return r
def txt_layout(l):
    """room names and furniture labels, not dimensions or other sheets' notes"""
    b = base(l); return bool(re.search(r"furn|room|area|k-text|^text$|חדר", b)) and not b.startswith("dim")
