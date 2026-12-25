"""Sync against a local fake gateway; and proof that nothing goes out when sync is not configured."""

import json
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar

import pytest

from wingman_memory import sync
from wingman_memory.store import Store

SECRET = "wp_agent_test_not_real"


def _newest_first(m):
    return -m["id"] if isinstance(m.get("id"), int) else 0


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
        if self.path.startswith("/remember/open"):  # an unregistered handle: readable by anyone
            return self._reply(200, {"handle": "open", "total": 0, "memories": []})
        if self.headers.get("Authorization") != f"Bearer {SECRET}":
            return self._reply(401, {"error": "unauthorized"})
        url = urllib.parse.urlsplit(self.path)
        if url.path != "/remember/me":
            return self._reply(404, {"error": "not found"})
        limit = int(urllib.parse.parse_qs(url.query).get("limit", ["10"])[0])
        newest = sorted(_Fake.remote, key=_newest_first)
        self._reply(200, {"handle": "me", "total": len(newest), "memories": newest[:limit]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        _Fake.seen.append(("POST", self.path, self.headers.get("Authorization"), body))
        # Like the real gateway: tags stored as str(tags), only the newest 50 kept (older ones are
        # deleted on insert), and the reply carries the new total but no id.
        now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())  # the real gateway's format
        tags = body.get("tags")
        nid = max([100] + [m["id"] for m in _Fake.remote if isinstance(m.get("id"), int)]) + 1
        _Fake.remote.append(
            {"id": nid, "note": body["note"], "tags": None if tags is None else str(tags), "saved_at": now}
        )
        _Fake.remote[:] = sorted(_Fake.remote, key=_newest_first)[:50]
        self._reply(200, {"saved": True, "handle": body.get("handle"), "total_memories": len(_Fake.remote)})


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
    assert out == {"pushed": 1, "skipped": 0, "held_back": 0, "errors": [], "hosted_total": 2, "handle": "me"}
    post = [x for x in gateway.seen if x[0] == "POST"]
    assert len(post) == 1 and post[0][1] == "/remember"
    assert post[0][2] == f"Bearer {SECRET}"
    assert post[0][3] == {"handle": "me", "note": "local only", "tags": "a"}
    assert SECRET not in json.dumps(post[0][3])
    assert SECRET not in json.dumps(out)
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


def test_older_remote_note_with_same_text_is_not_linked(tmp_path, gateway):
    # Another device saved "same" long ago; our push of "same" must link to the new copy only.
    gateway.remote[:] = [{"id": 1, "note": "same", "tags": "other", "saved_at": "2020-01-01 00:00:00"}]
    s = Store(tmp_path / "m.db")
    mine = s.add("same", ["mine"])
    sync.push(s)
    sync.pull(s)
    assert s.get(mine["id"])["remote_id"] == 101
    rows = [m for m in s.list(limit=50) if m["note"] == "same"]
    assert sorted((m["source"], m["tags"]) for m in rows) == [("local", "mine"), ("wingman", "other")]


def test_push_by_id_skips_pulled_and_already_pushed(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    sync.pull(s)
    pulled = next(m for m in s.list() if m["source"] == "wingman")
    local = s.add("once")
    assert sync.push(s, [local["id"]])["pushed"] == 1
    out = sync.push(s, [local["id"], pulled["id"]])
    assert (out["pushed"], out["skipped"]) == (0, 2)
    assert sync.push(s, [local["id"]], force=True)["pushed"] == 1


class _Redirect(BaseHTTPRequestHandler):
    target = ""

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(302)
        self.send_header("Location", _Redirect.target + self.path)
        self.end_headers()


def test_redirect_is_refused_and_secret_not_forwarded(monkeypatch):
    sink = HTTPServer(("127.0.0.1", 0), _Fake)
    hop = HTTPServer(("127.0.0.1", 0), _Redirect)
    for srv in (sink, hop):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Fake.seen = []
    _Redirect.target = f"http://localhost:{sink.server_port}"
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", f"http://127.0.0.1:{hop.server_port}")
    try:
        with pytest.raises(RuntimeError, match="redirect"):
            sync.pull(Store(":memory:"))
        assert _Fake.seen == []  # the redirect target never got a request, so never the header
    finally:
        sink.shutdown()
        hop.shutdown()


@pytest.mark.parametrize(
    "base",
    [
        "http://localhost.evil.example",
        "http://127.0.0.1.evil.example",
        "http://localhost@evil.example",
        "http://localhostevil.example",
        "https://user:pw@agent.example",
        "ftp://localhost",
        "http://localhost:notaport",
    ],
)
def test_base_url_bypasses_refused(monkeypatch, base):
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", base)
    with pytest.raises(sync.SyncNotConfigured):
        sync.config()


@pytest.mark.parametrize("base", ["https://agent.example", "http://localhost:8080", "http://127.0.0.1:1"])
def test_base_url_allowed(monkeypatch, base):
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", base)
    assert sync.config()["base"] == base


def test_secret_with_control_character_never_echoed(monkeypatch, tmp_path):
    bad = SECRET + "\nX-Injected: 1"
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", bad)
    monkeypatch.setenv("WINGMAN_MEMORY_DB", str(tmp_path / "srv.db"))
    from wingman_memory import server

    server._store = None
    out = server.wingman_pull()
    assert "error" in out and SECRET not in out["error"]
    stats = server.memory_stats()
    assert stats["sync_configured"] is False and SECRET not in json.dumps(stats)


@pytest.mark.parametrize(
    "reply", [b"not json", b"[1, 2]", b'{"memories": {"id": 1}, "total": 1}', b'{"memories": []}']
)
def test_malformed_gateway_reply_is_a_clean_error(monkeypatch, reply):
    class _Odd(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    srv = HTTPServer(("127.0.0.1", 0), _Odd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("WINGMAN_HANDLE", "me")
    monkeypatch.setenv("WINGMAN_SECRET", SECRET)
    monkeypatch.setenv("WINGMAN_BASE_URL", f"http://127.0.0.1:{srv.server_port}")
    try:
        with pytest.raises(RuntimeError):
            sync.pull(Store(":memory:"))
    finally:
        srv.shutdown()


def test_pull_skips_bad_items(tmp_path, gateway):
    gateway.remote[:] = [
        {"id": "x", "note": "a"},
        {"note": "b"},
        {"id": 5, "note": 7},
        {"id": 6, "note": "ok"},
    ]
    s = Store(tmp_path / "m.db")
    assert sync.pull(s) == {"pulled": 1, "already_here_or_skipped": 3, "hosted_total": 4, "handle": "me"}


def test_push_never_evicts_hosted_memories(tmp_path, gateway):
    # The gateway keeps 50 per handle and deletes the oldest on insert: push must stop at the cap.
    gateway.remote[:] = [
        {"id": i, "note": f"hosted {i}", "tags": None, "saved_at": "2026-12-01 00:00:00"}
        for i in range(1, 49)
    ]
    s = Store(tmp_path / "m.db")
    for i in range(5):
        s.add(f"local {i}")
    out = sync.push(s)
    assert (out["pushed"], out["held_back"], out["hosted_total"]) == (2, 3, 50)
    assert "handle is full" in out["note"]
    assert {m["id"] for m in gateway.remote} >= set(range(1, 49))  # nothing hosted was lost
    assert len(s.unpushed()) == 3  # held back, still waiting


def test_link_does_not_depend_on_the_local_clock(tmp_path, gateway, monkeypatch):
    from wingman_memory import store as store_mod

    fast = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))
    monkeypatch.setattr(store_mod, "_now", lambda: fast)  # this machine's clock is an hour ahead
    s = Store(tmp_path / "m.db")
    s.add("clock skew note")
    sync.push(s)
    sync.pull(s)
    assert [m["note"] for m in s.list(limit=50)].count("clock skew note") == 1


def test_tags_survive_a_round_trip_to_another_device(tmp_path, gateway):
    a = Store(tmp_path / "a.db")
    a.add("tagged", ["alpha", "beta"])
    sync.push(a)
    b = Store(tmp_path / "b.db")
    sync.pull(b)
    assert [m["note"] for m in b.list(tag="alpha")] == ["tagged"]


def test_push_refuses_an_unregistered_handle(tmp_path, gateway, monkeypatch):
    monkeypatch.setenv("WINGMAN_HANDLE", "open")  # e.g. a typo of the real handle
    s = Store(tmp_path / "m.db")
    s.add("private plan")
    with pytest.raises(RuntimeError, match="not registered"):
        sync.push(s)
    assert [x for x in gateway.seen if x[0] == "POST"] == []
    assert len(s.unpushed()) == 1


def test_push_probes_ownership_with_a_wrong_secret(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    s.add("n")
    sync.push(s)
    probes = [x for x in gateway.seen if x[0] == "GET" and x[2] != f"Bearer {SECRET}"]
    assert len(probes) == 1 and SECRET not in probes[0][2]


def test_identical_notes_pushed_together_link_in_order(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    x = s.add("twin", ["x"])
    y = s.add("twin", ["y"])
    sync.push(s)
    sync.pull(s)
    remote_tags = {m["id"]: m["tags"] for m in gateway.remote}
    assert remote_tags[s.get(x["id"])["remote_id"]] == "x"
    assert remote_tags[s.get(y["id"])["remote_id"]] == "y"


def test_push_with_a_malformed_newest_item_is_a_clean_error(tmp_path, gateway, monkeypatch):
    monkeypatch.setattr(sync, "_require_owned", lambda cfg, doing="": None)
    monkeypatch.setattr(sync, "_hosted", lambda cfg, limit: (1, [{"note": "no id"}]))
    s = Store(tmp_path / "m.db")
    s.add("n")
    with pytest.raises(RuntimeError, match="unexpected reply"):
        sync.push(s)


def test_pull_refuses_an_unregistered_handle(tmp_path, gateway, monkeypatch):
    monkeypatch.setenv("WINGMAN_HANDLE", "open")  # anyone can write here
    s = Store(tmp_path / "m.db")
    with pytest.raises(RuntimeError, match="Not pulling"):
        sync.pull(s)
    assert s.list() == []


def test_push_with_an_empty_id_list_sends_nothing(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    s.add("private: never chosen for the handle")
    out = sync.push(s, [])
    assert out["pushed"] == 0
    assert [r for r in gateway.seen if r[0] == "POST"] == []


def test_push_sends_an_id_given_twice_only_once(tmp_path, gateway):
    s = Store(tmp_path / "m.db")
    m = s.add("once")
    assert sync.push(s, [m["id"], m["id"]])["pushed"] == 1
    assert len([r for r in gateway.seen if r[0] == "POST"]) == 1
