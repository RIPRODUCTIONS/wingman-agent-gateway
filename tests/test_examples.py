"""The examples against a local stand-in for the gateway: they run to the end when it answers, and
stop with the reason (never "done") when it refuses. Nothing here touches the network."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
ME = {
    "identity": {"character": {"title": "t"}, "standing": {"tier": "new"}},
    "memory": [],
    "artifacts": [],
}
REPLIES = {
    "/v1/chat/completions": {"choices": [{"message": {"content": "hi"}}]},
    "/keys/issue": {"api_key": "wa_live_test"},
    "/agents/register": {"handle": "demo", "secret": "s"},
    "/jobs": {"job_id": "j1", "status": "queued"},
    "/jobs/j1": {"status": "done", "artifact_url": "u"},
    "/resume": ME,
    "/tools": {"tools": "x" * 300_000},  # the real catalogue is far longer than the 400 bytes shown
    "/vault": {"entries": [{"name": "demo-site"}]},
    "/vault/demo-site": {"value": {"username": "octocat"}},
}


@pytest.fixture
def gateway():
    class Fake(BaseHTTPRequestHandler):
        refuse: set = set()  # "METHOD /path" answered with 503
        seen: list = []

        def log_message(self, *a):
            pass

        def _any(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            path = self.path.split("?")[0]
            call = f"{self.command} {path}"
            self.seen.append(call)
            refused = call in self.refuse
            data = json.dumps({"error": "try later"} if refused else REPLIES.get(path, {})).encode()
            self.send_response(503 if refused else 200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = _any

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Fake.base = f"http://127.0.0.1:{srv.server_port}"
    yield Fake
    srv.shutdown()
    srv.server_close()


def run(name, base):
    if name.endswith(".sh"):
        cmd = ["bash", str(EXAMPLES / name)]
    else:  # same script, pointed at the stand-in and without the pauses between polls
        code = (
            "import sys, time; time.sleep = lambda s: None; sys.path.insert(0, sys.argv[1]);"
            "m = __import__(sys.argv[2]); m.BASE = sys.argv[3]; m.main()"
        )
        cmd = [sys.executable, "-B", "-c", code, str(EXAMPLES), name[:-3], base]
    env = {**os.environ, "BASE": base, "PYTHONIOENCODING": "utf-8", "no_proxy": "127.0.0.1"}
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)


@pytest.mark.parametrize(
    ("name", "last_call"),
    [
        ("agent_lifecycle.py", "GET /resume"),
        ("vault_browser_login.py", "DELETE /vault/demo-site"),
        ("python_client.py", "POST /tools/mortgage"),
        ("curl.sh", "POST /tools/concrete"),
    ],
)
def test_example_runs_to_its_last_step(gateway, name, last_call):
    r = run(name, gateway.base)
    assert r.returncode == 0, r.stderr
    assert gateway.seen[-1] == last_call


@pytest.mark.parametrize("name", ["agent_lifecycle.py", "vault_browser_login.py", "python_client.py"])
def test_a_refused_key_is_explained(gateway, name):
    gateway.refuse = {"POST /keys/issue"}
    r = run(name, gateway.base)
    assert r.returncode == 1
    assert "HTTP 503" in r.stderr and "try later" in r.stderr and "Traceback" not in r.stderr


def test_vault_example_never_claims_a_delete_that_failed(gateway):
    gateway.refuse = {"DELETE /vault/demo-site"}
    r = run("vault_browser_login.py", gateway.base)
    assert r.returncode == 1
    assert "entry deleted" not in r.stdout


def test_an_unreachable_gateway_is_explained():
    r = run("python_client.py", "http://127.0.0.1:9")
    assert r.returncode == 1
    assert "no usable answer" in r.stderr and "Traceback" not in r.stderr
