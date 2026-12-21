"""Sync against a local fake gateway; and proof that nothing goes out when sync is not configured."""

import json
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

from wingman_memory import sync
from wingman_memory.store import Store

SECRET = "wp_agent_test_not_real"


class _Fake(BaseHTTPRequestHandler):
    seen: ClassVar[list] = []
    remote: ClassVar[list] = [
        {"id": 11, "note": "remote note", "tags": None, "saved_at": "2026-12-20T10:00:00Z"}
    ]

    def log_message(self, *a):
        pass

    def _reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        _Fake.seen.append(("GET", self.path, self.headers.get("Authorization"), None))
        if self.headers.get("Authorization") != f"Bearer {SECRET}":
            return self._reply(401, {"error": "unauthorized"})
        self._reply(200, {"handle": "me", "memory": _Fake.remote})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        _Fake.seen.append(("POST", self.path, self.headers.get("Authorization"), body))
        # like the real gateway: the note joins the handle's memory, and no id is returned
        _Fake.remote.append({"id": 100 + len(_Fake.remote), "note": body["note"], "tags": None})
        self._reply(200, {"saved": True, "handle": body.get("handle")})


@pytest.fixture
def gateway(monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    _Fake.seen = []
    _Fake.remote = [{"id": 11, "note": "remote note", "tags": None, "saved_at": "2026-12-20T10:00:00Z"}]
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    yield _Fake
    srv.shutdown()


def test_pull_then_push_round_trip(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    local = s.add("local only", ["a"])
    assert sync.pull(s)["pulled"] == 1
    assert sync.pull(s)["pulled"] == 0  # deduped by remote id
    out = sync.push(s)
    assert out == {"pushed": 1, "errors": [], "handle": "me"}
    post = [x for x in gateway.seen if x[0] == "POST"]
    assert len(post) == 1 and post[0][1] == "/remember"
    assert post[0][2] == f"Bearer {SECRET}"
    assert post[0][3] == {"handle": "me", "note": "local only", "tags": ["a"]}
    assert "secret" not in post[0][3]
    assert s.get(local["id"])["pushed_at"]
    assert sync.push(s)["pushed"] == 0  # nothing left to push


def test_pull_after_push_links_instead_of_duplicating(tmp_path, gateway):
    # Found live on prod 12-21: push then pull stored the pushed note a second time.
    s = Store(tmp_path / "m.db")
    local = s.add("pushed then pulled")
    sync.push(s)
    out = sync.pull(s)
    assert out["pulled"] == 1  # only "remote note" is new
    notes = [m["note"] for m in s.list(limit=50)]
    assert notes.count("pushed then pulled") == 1
    assert s.get(local["id"])["remote_id"] is not None
    assert sync.pull(s)["pulled"] == 0


def test_no_network_when_not_configured(tmp_path, monkeypatch):
    for k in ("WINGMAN_HANDLE", "WINGMAN_SECRET", "WINGMAN_BASE_URL"):
        monkeypatch.delenv(k, raising=False)
    calls = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: calls.append(a))
    s = Store(tmp_path / "m.db")
    s.add("private")
    for fn in (sync.pull, sync.push):
        with pytest.raises(sync.SyncNotConfigured):
            fn(s)
    assert calls == []


def test_plain_http_base_refused(monkeypatch):
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", "http://example.com")
    with pytest.raises(sync.SyncNotConfigured):
        sync.config()


def test_server_tools_report_sync_off(tmp_path, monkeypatch):
    for k in ("WINGMAN_HANDLE", "WINGMAN_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("WINGMAN_MEMORY_DB", str(tmp_path / "srv.db"))
    from wingman_memory import server

    server._store = None
    assert "Sync is off" in server.wingman_pull()["error"]
    assert server.memory_stats()["sync_configured"] is False
    assert server.remember("hello from the tool")["note"] == "hello from the tool"
    assert server.search("hello")[0]["note"] == "hello from the tool"
