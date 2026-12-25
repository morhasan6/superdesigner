import json
import os

import pytest

import licensing
from licensing import License, LicenseError

DAY = 86400
A, B = "a" * 64, "b" * 64


@pytest.fixture(autouse=True)
def clocks(monkeypatch):
    """Both clocks of the computer, moved by hand."""
    real_time, real_mono = licensing.time.time, licensing.time.monotonic

    class C:
        wall = mono = 0

        def run(self, s):
            self.wall += s
            self.mono += s

    c = C()

    class T:
        time = staticmethod(lambda: real_time() + c.wall)
        monotonic = staticmethod(lambda: real_mono() + c.mono)
        strftime, localtime = staticmethod(licensing.time.strftime), staticmethod(licensing.time.localtime)

    monkeypatch.setattr(licensing, "time", T)
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    return c


def make(srv, tmp_path, name="lic.json", machine=A, env_key=""):
    return License(env_key, str(tmp_path / name), srv.url, srv.public_key, machine)


def code(lic):
    try:
        lic.require()
        return "ok"
    except LicenseError as e:
        return e.code


def test_full_story(srv, tmp_path, clocks):
    """no key -> trial -> ends -> bought -> works again without installing anything"""
    lic = make(srv, tmp_path)
    assert code(lic) == "no_key"
    k = srv.new()
    st = lic.activate(k["key"])
    assert st["active"] and st["days_left"] == 7 and st["type"] == "ניסיון"
    clocks.run(6.9 * DAY)
    srv.stop()                                  # no server: the local clock alone must end the trial
    assert code(make(srv, tmp_path)) == "offline"
    srv.start()
    clocks.run(-6.9 * DAY)
    # server time cannot be moved here, so end the trial in the database
    import sqlite3, time
    con = sqlite3.connect(srv.folder / "licenses.db"); con.execute("UPDATE licenses SET expires=?", (int(time.time()) - 5,)); con.commit(); con.close()
    lic2 = make(srv, tmp_path)
    assert code(lic2) == "expired" and code(lic2) == "expired"
    srv.act(k["id"], action="full", months=12)
    clocks.run(licensing.RETRY + 1)
    assert code(lic2) == "ok" and lic2.status()["type"] == "מלא"


def test_ends_during_a_session_without_internet(srv, tmp_path, clocks):
    lic = make(srv, tmp_path); lic.activate(srv.new(trial_days=1)["key"]); srv.stop()
    clocks.run(DAY - 60); assert code(lic) == "ok"
    clocks.run(120); assert code(lic) == "expired"
    srv.start()


def test_offline_day_and_clock_moved_back(srv, tmp_path, clocks):
    lic = make(srv, tmp_path); lic.activate(srv.new()["key"]); srv.stop()
    clocks.run(20 * 3600); lic = make(srv, tmp_path); assert code(lic) == "ok"
    clocks.run(5 * 3600); lic = make(srv, tmp_path); assert code(lic) == "offline"
    clocks.wall -= 10 * DAY                     # moving the clock back does not help
    clocks.run(licensing.RETRY + 1)
    lic = make(srv, tmp_path)
    assert lic._now() > lic.token["issued"] + 19 * 3600
    # and the remembered time cannot be edited out of the file
    f = tmp_path / "lic.json"; d = json.loads(f.read_text(encoding="utf-8")); d["body"]["seen"] = 0
    f.write_text(json.dumps(d), encoding="utf-8")
    assert code(make(srv, tmp_path)) == "offline"
    srv.start()
    assert code(make(srv, tmp_path)) == "ok"    # back online: works again


def test_copied_license_file(srv, tmp_path):
    make(srv, tmp_path).activate(srv.new()["key"])
    assert code(make(srv, tmp_path, machine=B)) == "wrong_machine"
    srv.stop()
    assert code(make(srv, tmp_path, machine=B)) in ("wrong_machine", "offline")
    srv.start()


def test_fake_server_is_not_believed(srv, tmp_path):
    lic = License("", str(tmp_path / "x"), srv.url, "11" * 32, A)
    with pytest.raises(LicenseError) as e:
        lic.activate(srv.new()["key"])
    assert e.value.code == "offline" and code(lic) in ("no_key", "offline")


def test_block_reaches_a_running_session(srv, tmp_path, clocks):
    k = srv.new(); lic = make(srv, tmp_path); lic.activate(k["key"])
    srv.act(k["id"], action="revoke"); assert code(lic) == "ok"
    clocks.run(licensing.RECHECK + 1); assert code(lic) == "revoked"
    srv.act(k["id"], action="restore"); clocks.run(licensing.RETRY + 1); assert code(lic) == "ok"


def test_key_from_settings_and_contact(srv, tmp_path):
    srv.web.post("/admin/settings", json={"contact": "דוגמה, 000"})
    k, k2 = srv.new(), srv.new(plan="full")
    assert code(make(srv, tmp_path, env_key=k["key"])) == "ok"
    lic = make(srv, tmp_path, env_key=k["key"]); lic.activate(k2["key"])
    assert make(srv, tmp_path, env_key=k["key"]).status()["type"] == "מלא"      # the old setting does not win back
    with pytest.raises(LicenseError, match="דוגמה, 000"):
        make(srv, tmp_path, "other.json").activate("WRONG-KEY")


def test_a_typo_does_not_break_a_working_license(srv, tmp_path):
    lic = make(srv, tmp_path); lic.activate(srv.new()["key"])
    with pytest.raises(LicenseError):
        lic.activate("AAAA")
    assert code(lic) == "ok"


def test_machine_id_is_stable():
    assert licensing.machine_id() == licensing.machine_id() and len(licensing.machine_id()) == 64
