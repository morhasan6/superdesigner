"""License server for the AutoCAD connector: one file, one SQLite database."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

DAY = 86400
TRIAL_OFFLINE = DAY          # how long a trial works without reaching the server
FULL_OFFLINE = 14 * DAY      # same, for a paying customer
SESSION = 12 * 3600
DATA_DIR = os.environ.get("DATA_DIR", "/data")
HERE = os.path.dirname(os.path.abspath(__file__))
ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"   # no look-alike characters

_lock = threading.RLock()


def now() -> int:
    return int(time.time())


def _connect() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(os.path.join(DATA_DIR, "licenses.db"), check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS licenses (
        id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, customer TEXT NOT NULL, email TEXT NOT NULL DEFAULT '',
        plan TEXT NOT NULL CHECK (plan IN ('trial','full')), trial_days INTEGER NOT NULL DEFAULT 7,
        created INTEGER NOT NULL, activated INTEGER, expires INTEGER, machine TEXT, revoked INTEGER NOT NULL DEFAULT 0,
        last_seen INTEGER, version TEXT);
    CREATE TABLE IF NOT EXISTS trial_machines (machine TEXT PRIMARY KEY, license_id INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, at INTEGER NOT NULL, license_id INTEGER, what TEXT NOT NULL);
    """)
    return con


db = _connect()


@contextmanager
def tx():
    with _lock:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def setting(name: str, default: str = "") -> str:
    with _lock:
        row = db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
    return row["value"] if row else default


def _init_secrets() -> None:
    with tx() as c:
        c.execute("INSERT OR IGNORE INTO settings VALUES ('session_secret', ?)", (secrets.token_hex(32),))
        if not c.execute("SELECT 1 FROM settings WHERE name='signing_key'").fetchone():
            raw = Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
            c.execute("INSERT INTO settings VALUES ('signing_key', ?)", (raw.hex(),))


_init_secrets()
SIGNER = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(setting("signing_key")))
PUBLIC_KEY = SIGNER.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


# --- rate limit -------------------------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)


def limit(request: Request, bucket: str, count: int, seconds: int) -> None:
    ip = request.headers.get("x-real-ip") or (request.client.host if request.client else "?")
    t = time.monotonic()
    with _lock:
        if len(_hits) > 20000:
            _hits.clear()
        q = _hits[f"{bucket}:{ip}"]
        while q and t - q[0] > seconds:
            q.popleft()
        if len(q) >= count:
            raise HTTPException(429, "יותר מדי ניסיונות. לנסות שוב בעוד כמה דקות.")
        q.append(t)


# --- public API, used by the connector --------------------------------------
class Check(BaseModel):
    key: str = Field(max_length=60)
    machine: str = Field(pattern=r"^[0-9a-f]{64}$")
    nonce: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: str = Field(default="", max_length=20)


def clean_key(text: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def log(c, license_id, what: str) -> None:
    c.execute("INSERT INTO events (at, license_id, what) VALUES (?,?,?)", (now(), license_id, what))


def refuse(code: str, status: int = 403) -> JSONResponse:
    return JSONResponse({"error": code, "contact": setting("contact")}, status)


@app.get("/health")
def health():
    with _lock:
        db.execute("SELECT 1 FROM licenses LIMIT 1").fetchone()
    return {"ok": True}


@app.get("/v1/public-key")
def public_key():
    return {"public_key": PUBLIC_KEY}


@app.post("/v1/check")
def check(body: Check, request: Request):
    """First call for a key activates it. Every later call confirms it is still good."""
    limit(request, "check", 60, 600)
    t = now()
    with tx() as c:
        row = c.execute("SELECT * FROM licenses WHERE key=?", (clean_key(body.key),)).fetchone()
        if not row:
            return refuse("unknown_key", 404)
        if row["revoked"]:
            return refuse("revoked")
        if row["machine"] and row["machine"] != body.machine:
            log(c, row["id"], "ניסיון שימוש ממחשב אחר נחסם")
            return refuse("wrong_machine")
        expires = row["expires"]
        if row["plan"] == "trial" and not row["machine"]:
            used = c.execute("SELECT license_id FROM trial_machines WHERE machine=?", (body.machine,)).fetchone()
            if used and used["license_id"] != row["id"]:
                log(c, row["id"], "נחסם: במחשב הזה כבר היה טריאל")
                return refuse("trial_used")
        if not row["activated"]:
            if row["plan"] == "trial":
                expires = t + row["trial_days"] * DAY
            c.execute("UPDATE licenses SET activated=?, expires=? WHERE id=?", (t, expires, row["id"]))
            log(c, row["id"], "הופעל")
        if expires is not None and t >= expires:
            return refuse("expired")
        if not row["machine"]:
            c.execute("UPDATE licenses SET machine=? WHERE id=?", (body.machine, row["id"]))
        if row["plan"] == "trial":
            c.execute("INSERT OR IGNORE INTO trial_machines VALUES (?,?)", (body.machine, row["id"]))
        c.execute("UPDATE licenses SET last_seen=?, version=? WHERE id=?", (t, body.version, row["id"]))
    payload = json.dumps({
        "plan": row["plan"], "machine": body.machine, "nonce": body.nonce, "issued": t, "expires": expires,
        "offline_until": t + (TRIAL_OFFLINE if row["plan"] == "trial" else FULL_OFFLINE),
        "customer": row["customer"], "contact": setting("contact"),
    }, ensure_ascii=False).encode()
    return {"payload": base64.b64encode(payload).decode(), "signature": base64.b64encode(SIGNER.sign(payload)).decode()}


# --- admin ------------------------------------------------------------------
def password() -> str:
    p = os.environ.get("ADMIN_PASSWORD", "")
    return p if len(p) >= 12 else ""


def _sign_session(exp: int) -> str:
    # the password is part of the signature, so changing it logs everyone out
    msg = f"{exp}:{hashlib.sha256(password().encode()).hexdigest()}".encode()
    return hmac.new(setting("session_secret").encode(), msg, hashlib.sha256).hexdigest()


def admin(request: Request) -> None:
    if not password():
        raise HTTPException(503, "לא הוגדרה סיסמת ניהול")
    exp, _, sig = request.cookies.get("session", "").partition(".")
    if not exp.isdigit() or int(exp) < now() or not hmac.compare_digest(sig.encode(), _sign_session(int(exp)).encode()):
        raise HTTPException(401, "צריך להתחבר")
    if request.method != "GET" and request.headers.get("x-admin") != "1":   # no cross-site form can send this
        raise HTTPException(403, "הבקשה נחסמה")


class Login(BaseModel):
    password: str = Field(max_length=200)


class NewLicense(BaseModel):
    customer: str = Field(min_length=1, max_length=120)
    email: str = Field(default="", max_length=200)
    plan: str = Field(default="trial", pattern="^(trial|full)$")
    trial_days: int = Field(default=7, ge=1, le=90)
    months: int | None = Field(default=None, ge=1, le=60)


class Action(BaseModel):
    action: str
    days: int = Field(default=7, ge=1, le=365)
    months: int | None = Field(default=None, ge=1, le=60)


class Settings(BaseModel):
    contact: str = Field(max_length=300)


@app.middleware("http")
async def headers(request: Request, call_next):
    r = await call_next(request)
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["X-Robots-Tag"] = "noindex"
    r.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                            "style-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
    return r


@app.get("/", response_class=HTMLResponse)
def page():
    with open(os.path.join(HERE, "admin.html"), encoding="utf-8") as f:
        return f.read()


@app.post("/admin/login")
def login(body: Login, request: Request, response: Response):
    limit(request, "login", 8, 900)
    if not password():
        raise HTTPException(503, "לא הוגדרה סיסמת ניהול. מוסיפים ב-Railway משתנה ADMIN_PASSWORD באורך 12 תווים לפחות.")
    if not hmac.compare_digest(body.password.encode(), password().encode()):
        raise HTTPException(401, "סיסמה שגויה")
    exp = now() + SESSION
    response.set_cookie("session", f"{exp}.{_sign_session(exp)}", max_age=SESSION, httponly=True,
                        secure=os.environ.get("INSECURE_COOKIE") != "1", samesite="strict")
    return {"ok": True}


@app.post("/admin/logout", dependencies=[Depends(admin)])
def logout(response: Response):
    response.delete_cookie("session")
    return {"ok": True}


def pretty(key: str) -> str:
    return "-".join(key[i:i + 5] for i in range(0, len(key), 5))


def status_of(r) -> str:
    if r["revoked"]:
        return "revoked"
    if r["expires"] is not None and now() >= r["expires"]:
        return "expired"
    return "active" if r["activated"] else "waiting"


def add_months(t: int, months: int) -> int:
    d = time.gmtime(t)
    m = d.tm_mon - 1 + months
    year, month = d.tm_year + m // 12, m % 12 + 1
    last = [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    import calendar
    return calendar.timegm((year, month, min(d.tm_mday, last[month - 1]), d.tm_hour, d.tm_min, d.tm_sec))


@app.get("/admin/licenses", dependencies=[Depends(admin)])
def licenses():
    with _lock:
        rows = db.execute("SELECT * FROM licenses ORDER BY id DESC").fetchall()
        ev = db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 1000").fetchall()
    return {"contact": setting("contact"), "licenses": [{
        "id": r["id"], "key": pretty(r["key"]), "customer": r["customer"], "email": r["email"], "plan": r["plan"],
        "trial_days": r["trial_days"], "created": r["created"], "activated": r["activated"], "expires": r["expires"],
        "locked": bool(r["machine"]), "last_seen": r["last_seen"], "version": r["version"], "status": status_of(r),
        "events": [{"at": e["at"], "what": e["what"]} for e in ev if e["license_id"] == r["id"]][:8]} for r in rows]}


@app.post("/admin/licenses", dependencies=[Depends(admin)])
def create(body: NewLicense):
    key = "".join(secrets.choice(ALPHABET) for _ in range(20))
    expires = add_months(now(), body.months) if body.plan == "full" and body.months else None
    with tx() as c:
        cur = c.execute("INSERT INTO licenses (key,customer,email,plan,trial_days,created,expires) VALUES (?,?,?,?,?,?,?)",
                        (key, body.customer.strip(), body.email.strip(), body.plan, body.trial_days, now(), expires))
        log(c, cur.lastrowid, "נוצר טריאל" if body.plan == "trial" else "נוצר רישיון מלא")
    return {"id": cur.lastrowid, "key": pretty(key)}


@app.post("/admin/licenses/{lid}", dependencies=[Depends(admin)])
def act(lid: int, body: Action):
    with tx() as c:
        r = c.execute("SELECT * FROM licenses WHERE id=?", (lid,)).fetchone()
        if not r:
            raise HTTPException(404, "הרישיון לא נמצא")
        if body.action == "extend":
            if r["plan"] != "trial":
                raise HTTPException(400, "הארכה בימים היא רק לטריאל")
            if r["activated"]:
                c.execute("UPDATE licenses SET expires=? WHERE id=?", (max(r["expires"], now()) + body.days * DAY, lid))
            else:
                c.execute("UPDATE licenses SET trial_days=trial_days+? WHERE id=?", (body.days, lid))
            log(c, lid, f"הוארך ב-{body.days} ימים")
        elif body.action == "full":
            start = max(r["expires"] or 0, now()) if r["plan"] == "full" else now()   # renewal keeps the days left
            c.execute("UPDATE licenses SET plan='full', revoked=0, expires=? WHERE id=?",
                      (add_months(start, body.months) if body.months else None, lid))
            log(c, lid, f"רישיון מלא ל-{body.months} חודשים" if body.months else "רישיון מלא ללא הגבלת זמן")
        elif body.action == "release":
            c.execute("UPDATE licenses SET machine=NULL WHERE id=?", (lid,))
            log(c, lid, "שוחרר מהמחשב, יינעל למחשב הבא שיפעיל אותו")
        elif body.action in ("revoke", "restore"):
            c.execute("UPDATE licenses SET revoked=? WHERE id=?", (int(body.action == "revoke"), lid))
            log(c, lid, "נחסם" if body.action == "revoke" else "הוחזר לפעילות")
        else:
            raise HTTPException(400, "פעולה לא מוכרת")
    return {"ok": True}


@app.post("/admin/settings", dependencies=[Depends(admin)])
def save_settings(body: Settings):
    with tx() as c:
        c.execute("INSERT INTO settings VALUES ('contact', ?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                  (body.contact.strip(),))
    return {"ok": True}


@app.get("/admin/backup", dependencies=[Depends(admin)])
def backup():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    out = sqlite3.connect(path)
    with _lock:
        db.backup(out)
    out.close()
    return FileResponse(path, filename=time.strftime("licenses-%Y-%m-%d.db"), background=BackgroundTask(os.unlink, path))
