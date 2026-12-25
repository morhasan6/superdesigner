"""Runs the real license server next to the connector, so both sides are tested together."""
import os
import pathlib
import socket
import subprocess
import sys
import time

import httpx
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
PASSWORD = "unit-test-only-value"


class Server:
    def __init__(self, folder):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url, self.folder, self.proc = f"http://127.0.0.1:{self.port}", folder, None
        self.start()
        self.web = httpx.Client(base_url=self.url, headers={"X-Admin": "1"}, trust_env=False)
        assert self.web.post("/admin/login", json={"password": PASSWORD}).status_code == 200
        self.public_key = self.web.get("/v1/public-key").json()["public_key"]

    def start(self):
        env = {**os.environ, "DATA_DIR": str(self.folder), "ADMIN_PASSWORD": PASSWORD, "INSECURE_COOKIE": "1"}
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(self.port), "--log-level", "warning"],
                                     cwd=ROOT.parent / "license-server", env=env)
        for _ in range(100):
            try:
                if httpx.get(self.url + "/health", trust_env=False).status_code == 200:
                    return
            except httpx.TransportError:
                time.sleep(0.1)
        raise RuntimeError("license server did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(10)

    def new(self, **k):
        return self.web.post("/admin/licenses", json={"customer": "דנה כהן", **k}).json()

    def act(self, lid, **k):
        r = self.web.post(f"/admin/licenses/{lid}", json=k)
        assert r.status_code == 200, r.text


@pytest.fixture
def srv(tmp_path):
    folder = tmp_path / "srv"
    folder.mkdir()
    s = Server(folder)
    yield s
    s.stop()
