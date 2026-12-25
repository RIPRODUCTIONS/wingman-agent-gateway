"""Opt-in sync with a Wingman Protocol handle. Nothing here runs unless the user set a handle
and secret (WINGMAN_HANDLE, WINGMAN_SECRET). The secret is only sent as a Bearer header to the
configured base URL (https, or plain http to localhost for testing), is never forwarded on a
redirect, and is never logged or put in a returned value or error message."""

from __future__ import annotations

import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request

from .store import Store

DEFAULT_BASE = "https://agent.wingmanprotocol.com"
# The gateway keeps the newest 50 memories per handle and deletes older ones on each insert
# (MAX_RECALL_PER_HANDLE). push() never sends a memory that would push one off the handle.
HOSTED_CAP = 50
TIMEOUT_S = 20
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class SyncNotConfigured(RuntimeError):
    pass


class _HTTPStatus(RuntimeError):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies every header, Authorization included, onto a redirected request, to any
    host and even from https to http. Refuse redirects instead of following them."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_opener = urllib.request.build_opener(_NoRedirect)


def _printable(value: str) -> bool:
    return all(0x20 < ord(ch) != 0x7F for ch in value)


def _check_base(base: str) -> str:
    try:
        u = urllib.parse.urlsplit(base)
        host = u.hostname or ""
        has_userinfo = u.username is not None or u.password is not None
        u.port  # noqa: B018 — raises ValueError on a malformed port
    except ValueError:
        raise SyncNotConfigured("WINGMAN_BASE_URL is not a valid URL") from None
    ok = (
        not has_userinfo
        and bool(host)
        and (u.scheme == "https" or (u.scheme == "http" and host in _LOCAL_HOSTS))
    )
    if not ok:
        raise SyncNotConfigured(
            "WINGMAN_BASE_URL must be https (or plain http to localhost for testing), "
            "with no user:password@ part"
        )
    return base


def config() -> dict | None:
    handle = (os.environ.get("WINGMAN_HANDLE") or "").strip()
    secret = (os.environ.get("WINGMAN_SECRET") or "").strip()
    if not handle or not secret:
        return None
    if not _printable(handle) or not _printable(secret):
        # never echo the value: a header error would otherwise carry the secret into the reply
        raise SyncNotConfigured(
            "WINGMAN_HANDLE and WINGMAN_SECRET must not contain spaces or control characters"
        )
    base = _check_base((os.environ.get("WINGMAN_BASE_URL") or DEFAULT_BASE).strip().rstrip("/"))
    return {"handle": handle, "secret": secret, "base": base}


def _require() -> dict:
    cfg = config()
    if cfg is None:
        raise SyncNotConfigured(
            "Sync is off: set WINGMAN_HANDLE and WINGMAN_SECRET to pull from or push to a "
            "Wingman Protocol handle. Free handle: POST https://agent.wingmanprotocol.com/agents/register. "
            "Your local memory works without it."
        )
    return cfg


def _request(cfg: dict, method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        cfg["base"] + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {cfg['secret']}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "wingman-memory/0.1",
        },
    )
    try:
        with _opener.open(req, timeout=TIMEOUT_S) as r:
            raw = r.read().decode() or "{}"
    except urllib.error.HTTPError as e:
        if 300 <= e.code < 400:
            raise RuntimeError(f"Wingman answered {method} {path} with a redirect; not followed") from None
        raise _HTTPStatus(e.code, f"Wingman returned HTTP {e.code} for {method} {path}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"could not reach Wingman ({type(e.reason).__name__})") from None
    except Exception as e:  # noqa: BLE001 — never let a message that may hold the header escape
        raise RuntimeError(f"request to Wingman failed ({type(e).__name__})") from None
    try:
        out = json.loads(raw)
    except ValueError:
        raise RuntimeError(f"Wingman sent a reply that is not JSON for {method} {path}") from None
    if not isinstance(out, dict):
        raise RuntimeError(f"Wingman sent an unexpected reply for {method} {path}")  # noqa: TRY004 — one error type for the tools
    return out


def _hosted(cfg: dict, limit: int) -> tuple[int, list]:
    """GET /remember/{handle}: the handle's memories, newest first (at most HOSTED_CAP), and the
    total it holds."""
    path = f"/remember/{urllib.parse.quote(cfg['handle'], safe='')}?limit={int(limit)}"
    data = _request(cfg, "GET", path)
    memories, total = data.get("memories"), data.get("total")
    if not isinstance(memories, list) or not isinstance(total, int):
        raise RuntimeError("Wingman sent an unexpected reply for its memory list")  # noqa: TRY004
    return total, memories


def _require_owned(cfg: dict, doing: str = "pushing") -> None:
    """Refuse to push to a handle anyone can read. The gateway lets an unregistered handle be
    written with any secret and read by anyone, so a mistyped WINGMAN_HANDLE would publish every
    note. A registered handle refuses a wrong secret: ask with a random one and expect 401/403."""
    probe = dict(cfg, secret="wm-ownership-probe-" + secrets.token_hex(8))
    try:
        _hosted(probe, 1)
    except _HTTPStatus as e:
        if e.code in (401, 403):
            return
        raise
    raise RuntimeError(
        f"Not {doing}: the handle {cfg['handle']!r} is not registered, so anyone can read and write "
        "it. Check WINGMAN_HANDLE, or register the handle first."
    )


def _by_remote_id(m) -> int:
    return m["id"] if isinstance(m, dict) and isinstance(m.get("id"), int) else 0


def pull(store: Store) -> dict:
    """Copy every memory the handle holds (up to HOSTED_CAP) into the local file, deduped by
    remote id."""
    cfg = _require()
    # An unregistered handle is open to anyone, so its notes may be a stranger's (even text meant
    # to steer the model reading context()). Only pull from a handle that is really yours.
    _require_owned(cfg, "pulling")
    total, memory = _hosted(cfg, HOSTED_CAP)
    added = skipped = 0
    for m in sorted(memory, key=_by_remote_id):  # oldest first, so twins link in push order
        try:
            rid, note = int(m["id"]), m["note"]
        except (TypeError, KeyError, ValueError):
            skipped += 1
            continue
        if not isinstance(note, str) or not note.strip():
            skipped += 1
            continue
        if store.upsert_remote(rid, note, m.get("tags"), m.get("saved_at")):
            added += 1
        else:
            skipped += 1
    return {
        "pulled": added,
        "already_here_or_skipped": skipped,
        "hosted_total": total,
        "handle": cfg["handle"],
    }


def push(store: Store, ids: list[int] | None = None, force: bool = False) -> dict:
    """Send local memories to POST /remember: by default every local one not pushed yet. With ids,
    only those (an empty list sends nothing); one that came from Wingman or was already pushed is skipped unless force=True.
    Never sends more than the handle has room for: past HOSTED_CAP the gateway would delete the
    handle's oldest memories, so those are held back and reported instead."""
    cfg = _require()
    # Only a missing list means "everything": an empty one names nothing, so it sends nothing. An id
    # given twice is sent once.
    wanted = store.unpushed() if ids is None else [store.get(i) for i in dict.fromkeys(ids)]
    items = [m for m in wanted if m]
    todo = [
        m
        for m in items
        if force or (m["source"] == "local" and not m["pushed_at"] and m["remote_id"] is None)
    ]
    out = {"pushed": 0, "skipped": len(items) - len(todo), "held_back": 0, "errors": []}
    if todo:
        _require_owned(cfg, "pushing")
        total, newest = _hosted(cfg, 1)
        try:
            floor = int(newest[0]["id"]) if newest else 0
        except (TypeError, KeyError, ValueError):
            raise RuntimeError("Wingman sent an unexpected reply for its memory list") from None
        for m in todo:
            if total >= HOSTED_CAP:
                out["held_back"] += 1
                continue
            body = {"handle": cfg["handle"], "note": m["note"]}
            if m["tags"]:
                body["tags"] = m["tags"]  # comma-joined: the gateway stores str(tags)
            try:
                res = _request(cfg, "POST", "/remember", body)
            except RuntimeError as e:
                out["errors"].append({"id": m["id"], "error": str(e)})
                continue
            if res.get("saved"):
                store.mark_pushed(m["id"], floor)
                out["pushed"] += 1
                t = res.get("total_memories")
                total = t if isinstance(t, int) else total + 1
            else:
                out["errors"].append({"id": m["id"], "error": "not saved"})
        out["hosted_total"] = total
    if out["held_back"]:
        out["note"] = (
            f"Your handle is full: it keeps at most {HOSTED_CAP} memories and drops the oldest when a "
            "new one arrives, and the gateway has no way to delete them today. These were held back "
            "so nothing on the handle is lost; they stay in your local file."
        )
    out["handle"] = cfg["handle"]
    return out
