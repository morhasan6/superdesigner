"""License check: a signed answer from the license server, kept on disk for short offline periods."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import product

RECHECK = 6 * 3600          # confirm with the server this often while running
RETRY = 120                 # after a failed connection, wait this long before trying again
TIMEOUT = 8

MESSAGES = {
    "no_key": "כדי להתחיל צריך מפתח רישיון. אפשר להדביק אותו כאן בשיחה.",
    "unknown_key": "המפתח לא מוכר. כדאי לבדוק שהועתק במלואו.",
    "expired": "תקופת השימוש הסתיימה. השרטוטים וכל עותקי העבודה נשארים אצלך ונפתחים ב-AutoCAD כרגיל.",
    "revoked": "הרישיון אינו פעיל.",
    "wrong_machine": "המפתח כבר הופעל במחשב אחר. אפשר לבקש להעביר אותו למחשב הזה.",
    "trial_used": "במחשב הזה כבר היתה תקופת ניסיון.",
    "offline": "לא הצלחתי לאמת את הרישיון כי אין חיבור לשרת. צריך להתחבר לאינטרנט ולנסות שוב.",
}


class LicenseError(RuntimeError):
    def __init__(self, code: str, contact: str = ""):
        self.code = code
        text = MESSAGES.get(code, MESSAGES["offline"])
        if contact and code not in ("no_key", "offline"):
            text += f" לפרטים ורכישה: {contact}"
        super().__init__(text)


class Refused(Exception):
    """The server answered, and the answer is no."""

    def __init__(self, code: str, contact: str):
        self.code, self.contact = code, contact


def machine_id() -> str:
    parts = [product.SLUG]
    if sys.platform == "win32":
        import ctypes
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            parts.append(winreg.QueryValueEx(k, "MachineGuid")[0])
        serial = ctypes.c_ulong()
        root = os.environ.get("SystemDrive", "C:") + "\\"
        if ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, None, 0):
            parts.append(str(serial.value))
    else:
        with open("/etc/machine-id") as f:
            parts.append(f.read().strip())
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()      # the Windows store, so office networks that inspect traffic work
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    return ctx


def _clean(key: str) -> str:
    return "".join(c for c in key.upper() if c.isascii() and c.isalnum())


class License:
    def __init__(self, env_key: str = "", path: str | None = None, server: str | None = None, public_key: str | None = None,
                 machine: str | None = None):
        self.path = path or os.path.join(product.data_dir(), "license.json")
        self.server = (server or product.LICENSE_SERVER).rstrip("/")
        self.public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key or product.PUBLIC_KEY))
        self.machine = machine or machine_id()
        self.lock = threading.RLock()
        self.state = self._load()
        self.token: dict | None = None
        self.online_at: float | None = None      # monotonic time of the last good answer in this run
        self.tried_at: float | None = None
        self.refusal: Refused | None = None
        env_key = _clean(env_key)
        if env_key and env_key != self.state.get("env_key"):    # a new key in the settings wins once
            self.state = {"env_key": env_key, "key": env_key, "seen": self.state.get("seen", 0)}
            self._save()
        self._read_saved()

    # --- file ---------------------------------------------------------------
    def _mac(self, body: dict) -> str:
        text = json.dumps(body, sort_keys=True, ensure_ascii=False)
        return hmac.new((self.machine + product.PUBLIC_KEY).encode(), text.encode(), hashlib.sha256).hexdigest()

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            body = data["body"]
            if hmac.compare_digest(data["mac"], self._mac(body)):
                return body
            return {"key": str(body.get("key", "")), "env_key": str(body.get("env_key", ""))}     # edited by hand: only the key is kept
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _save(self) -> None:
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"body": self.state, "mac": self._mac(self.state)}, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        except OSError:
            pass            # a read-only disk must not stop a valid license

    def _read_saved(self) -> None:
        try:
            self.token = self._verify(self.state["payload"], self.state["signature"], None)
        except (KeyError, ValueError, TypeError, InvalidSignature):
            self.token = None

    def _verify(self, payload: str, signature: str, nonce: str | None) -> dict:
        raw = base64.b64decode(payload)
        self.public.verify(base64.b64decode(signature), raw)
        t = json.loads(raw)
        if t["machine"] != self.machine or (nonce and t["nonce"] != nonce):
            raise ValueError("answer is for something else")
        return t

    # --- time ---------------------------------------------------------------
    def _now(self) -> float:
        """The server's clock once it answered in this run, otherwise a clock that never goes back."""
        if self.online_at is not None and self.token:
            return self.token["issued"] + time.monotonic() - self.online_at
        return max(time.time(), self.state.get("seen", 0))

    # --- server -------------------------------------------------------------
    def _ask(self, key: str) -> None:
        nonce = os.urandom(16).hex()
        body = json.dumps({"key": key, "machine": self.machine, "nonce": nonce, "version": product.VERSION}).encode()
        req = urllib.request.Request(self.server + "/v1/check", body,
                                     {"Content-Type": "application/json", "User-Agent": f"{product.SLUG}/{product.VERSION}"})
        self.tried_at = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=_context()) as r:
                answer = json.load(r)
        except urllib.error.HTTPError as exc:
            try:
                data = json.load(exc)
                code = data.get("error")
            except (ValueError, AttributeError, OSError):
                code = None
            if code in MESSAGES:
                raise Refused(code, str(data.get("contact") or "")) from None
            raise ConnectionError(f"license server answered {exc.code}") from None
        try:
            token = self._verify(answer["payload"], answer["signature"], nonce)
        except (KeyError, ValueError, TypeError, InvalidSignature):
            raise ConnectionError("the answer is not from the license server") from None
        self.token, self.online_at, self.refusal = token, time.monotonic(), None
        self.state.update(key=key, payload=answer["payload"], signature=answer["signature"], seen=token["issued"])
        self._save()

    def _refuse(self, r: Refused) -> None:
        self.refusal, self.token, self.online_at = r, None, None
        self.state.pop("payload", None)
        self.state.pop("signature", None)
        self._save()

    # --- used by the connector ------------------------------------------------
    def activate(self, key: str) -> dict:
        key = _clean(key)
        if not key:
            raise LicenseError("no_key")
        with self.lock:
            try:
                self._ask(key)
            except Refused as r:
                if key == self.state.get("key") or not self.token:
                    self._refuse(r)
                raise LicenseError(r.code, r.contact) from None
            except (OSError, ValueError):
                raise LicenseError("offline") from None
            return self.status()

    def require(self) -> None:
        """Raise LicenseError unless the connector may work right now."""
        with self.lock:
            key = self.state.get("key")
            if not key:
                raise LicenseError("no_key")
            mono = time.monotonic()
            due = self.online_at is None or mono - self.online_at > RECHECK
            t = self.token
            ended = t and t["expires"] is not None and self._now() >= t["expires"]      # maybe extended or bought
            waited = self.tried_at is None or mono - self.tried_at > RETRY
            if (due or ended) and waited:
                try:
                    self._ask(key)
                except Refused as r:
                    self._refuse(r)
                except (OSError, ValueError):
                    pass
            if self.refusal:
                raise LicenseError(self.refusal.code, self.refusal.contact)
            t = self.token
            if not t:
                raise LicenseError("offline")
            now = self._now()
            if t["expires"] is not None and now >= t["expires"]:
                raise LicenseError("expired", t.get("contact", ""))
            if now >= t["offline_until"]:
                raise LicenseError("offline")
            if now - self.state.get("seen", 0) > 60:
                self.state["seen"] = int(now)
                self._save()

    def status(self) -> dict:
        with self.lock:
            try:
                self.require()
            except LicenseError as exc:
                return {"active": False, "reason": exc.code, "message": str(exc)}
            t = self.token
            out = {"active": True, "type": "ניסיון" if t["plan"] == "trial" else "מלא", "customer": t["customer"],
                   "expires": "ללא הגבלת זמן"}
            if t["expires"] is not None:
                left = t["expires"] - self._now()
                out["expires"] = time.strftime("%d.%m.%Y %H:%M", time.localtime(t["expires"]))
                out["days_left"] = int(-(-left // 86400))
            return out
