import base64, importlib, json, os, sys
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
A, B, N, DAY = "a" * 64, "b" * 64, "0" * 32, 86400
H = {"X-Admin": "1"}


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ADMIN_PASSWORD", "unit-test-only-value")
    sys.modules.pop("app", None)
    m = importlib.import_module("app")
    m.clock = 1_800_000_000
    m.now = lambda: m.clock
    m.SESSION = 400 * DAY      # the tests move the clock
    m.web = TestClient(m.app, base_url="https://t")
    assert m.web.post("/admin/login", json={"password": "unit-test-only-value"}).status_code == 200
    return m


def new(s, **k):
    return s.web.post("/admin/licenses", json={"customer": "דנה", **k}, headers=H).json()


def check(s, key, machine=A):
    r = s.web.post("/v1/check", json={"key": key, "machine": machine, "nonce": N})
    j = r.json()
    if r.status_code != 200:
        return j["error"]
    raw = base64.b64decode(j["payload"])
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(s.PUBLIC_KEY)).verify(base64.b64decode(j["signature"]), raw)
    return json.loads(raw)


def act(s, i, **k):
    r = s.web.post(f"/admin/licenses/{i}", json=k, headers=H)
    assert r.status_code == 200, r.text


def test_trial_counts_from_activation(s):
    l = new(s)
    s.clock += 30 * DAY
    p = check(s, l["key"].lower())
    assert p["expires"] == s.clock + 7 * DAY and p["offline_until"] == s.clock + DAY
    s.clock += 7 * DAY - 1
    assert check(s, l["key"])["plan"] == "trial"
    s.clock += 1
    assert check(s, l["key"]) == "expired"


def test_upgrade_keeps_key(s):
    l = new(s); check(s, l["key"]); s.clock += 9 * DAY
    act(s, l["id"], action="full", months=12)
    p = check(s, l["key"])
    assert p["plan"] == "full" and p["expires"] - s.clock in (365 * DAY, 366 * DAY)
    end = p["expires"]; act(s, l["id"], action="full", months=12)
    assert check(s, l["key"])["expires"] - end >= 365 * DAY
    act(s, l["id"], action="full")
    assert check(s, l["key"])["expires"] is None


def test_machine_lock_and_release(s):
    l = new(s); first = check(s, l["key"])
    assert check(s, l["key"], B) == "wrong_machine"
    act(s, l["id"], action="release"); s.clock += DAY
    assert check(s, l["key"], B)["expires"] == first["expires"]     # moving does not restart the trial
    assert check(s, l["key"], A) == "wrong_machine"


def test_one_trial_per_computer(s):
    a, b = new(s), new(s); check(s, a["key"])
    assert check(s, b["key"]) == "trial_used"
    act(s, b["id"], action="full")
    assert check(s, b["key"])["plan"] == "full"


def test_revoke_extend(s):
    l = new(s); check(s, l["key"])
    act(s, l["id"], action="revoke"); assert check(s, l["key"]) == "revoked"
    act(s, l["id"], action="restore"); s.clock += 8 * DAY
    act(s, l["id"], action="extend", days=7)
    assert check(s, l["key"])["expires"] == s.clock + 7 * DAY
    w = new(s, trial_days=7); act(s, w["id"], action="extend", days=3)
    assert check(s, w["key"], B)["expires"] == s.clock + 10 * DAY


def test_bad_requests(s):
    assert check(s, "NOPE") == "unknown_key"
    assert s.web.post("/v1/check", json={"key": "x", "machine": "z", "nonce": N}).status_code == 422


def test_admin_is_closed(s):
    out = TestClient(s.app, base_url="https://t")
    assert out.get("/admin/licenses").status_code == out.get("/admin/backup").status_code == 401
    assert out.post("/admin/licenses", json={"customer": "x"}, headers=H).status_code == 401
    assert s.web.post("/admin/licenses", json={"customer": "x"}).status_code == 403      # no X-Admin header
    codes = [out.post("/admin/login", json={"password": "wrong"}).status_code for _ in range(10)]
    assert codes[0] == 401 and codes[-1] == 429


def test_no_password_means_closed(s, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "short")
    assert s.web.get("/admin/licenses").status_code == 503
    assert s.web.post("/admin/login", json={"password": "short"}).status_code == 503


def test_backup_and_restart_keep_the_signing_key(s):
    key = s.PUBLIC_KEY
    assert s.web.get("/admin/backup").content[:15] == b"SQLite format 3"
    sys.modules.pop("app")
    assert importlib.import_module("app").PUBLIC_KEY == key
