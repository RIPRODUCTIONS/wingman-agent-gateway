"""Opt-in sync with a Wingman Protocol handle. Nothing here runs unless the user set a handle
and secret (WINGMAN_HANDLE, WINGMAN_SECRET). The secret is only sent as a Bearer header to the
configured base URL (https, or plain http to localhost for testing), is never forwarded on a
redirect, and is never logged or put in a returned value or error message."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from .store import Store

DEFAULT_BASE = "https://agent.wingmanprotocol.com"
TIMEOUT_S = 20
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class SyncNotConfigured(RuntimeError):
    pass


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
        raise RuntimeError(f"Wingman returned HTTP {e.code} for {method} {path}") from None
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


def pull(store: Store) -> dict:
    """Copy the handle's memories from GET /resume into the local file (dedupe by remote id)."""
    cfg = _require()
    memory = _request(cfg, "GET", "/resume").get("memory") or []
    if not isinstance(memory, list):
        raise RuntimeError("Wingman sent an unexpected /resume reply (memory is not a list)")  # noqa: TRY004
    added = skipped = 0
    for m in memory:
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
    return {"pulled": added, "already_here_or_skipped": skipped, "handle": cfg["handle"]}


def push(store: Store, ids: list[int] | None = None, force: bool = False) -> dict:
    """Send local memories to POST /remember: by default every local one not pushed yet. With ids,
    only those; one that came from Wingman or was already pushed is skipped unless force=True."""
    cfg = _require()
    items = [store.get(i) for i in ids] if ids else store.unpushed()
    pushed, skipped, errors = 0, 0, []
    for m in items:
        if not m:
            continue
        if not force and (m["source"] != "local" or m["pushed_at"] or m["remote_id"] is not None):
            skipped += 1
            continue
        body = {"handle": cfg["handle"], "note": m["note"]}
        if m["tags"]:
            body["tags"] = m[
                "tags"
            ]  # comma-joined: the gateway stores str(tags), so a list would land as "['a']"
        try:
            res = _request(cfg, "POST", "/remember", body)
        except RuntimeError as e:
            errors.append({"id": m["id"], "error": str(e)})
            continue
        if res.get("saved"):
            store.mark_pushed(m["id"])
            pushed += 1
        else:
            errors.append({"id": m["id"], "error": "not saved"})
    return {"pushed": pushed, "skipped": skipped, "errors": errors, "handle": cfg["handle"]}
