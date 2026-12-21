"""Opt-in sync with a Wingman Protocol handle. Nothing here runs unless the user set a handle
and secret (WINGMAN_HANDLE, WINGMAN_SECRET). The secret is only ever sent as a Bearer header to
the configured base URL, and never logged or returned."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .store import Store

DEFAULT_BASE = "https://agent.wingmanprotocol.com"
TIMEOUT_S = 20


class SyncNotConfigured(RuntimeError):
    pass


def config() -> dict | None:
    handle = (os.environ.get("WINGMAN_HANDLE") or "").strip()
    secret = (os.environ.get("WINGMAN_SECRET") or "").strip()
    if not handle or not secret:
        return None
    base = (os.environ.get("WINGMAN_BASE_URL") or DEFAULT_BASE).strip().rstrip("/")
    if (
        not base.startswith("https://")
        and not base.startswith("http://127.0.0.1")
        and not base.startswith("http://localhost")
    ):
        raise SyncNotConfigured("WINGMAN_BASE_URL must be https (or a localhost URL for testing)")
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
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Wingman returned HTTP {e.code} for {method} {path}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"could not reach Wingman: {e.reason}") from None


def pull(store: Store) -> dict:
    """Copy the handle's memories from GET /resume into the local file (dedupe by remote id)."""
    cfg = _require()
    data = _request(cfg, "GET", "/resume")
    added = skipped = 0
    for m in data.get("memory") or []:
        if not isinstance(m, dict) or m.get("id") is None or not m.get("note"):
            skipped += 1
            continue
        if store.upsert_remote(int(m["id"]), m["note"], m.get("tags"), m.get("saved_at")):
            added += 1
        else:
            skipped += 1
    return {"pulled": added, "already_here_or_skipped": skipped, "handle": cfg["handle"]}


def push(store: Store, ids: list[int] | None = None) -> dict:
    """Send chosen local memories (default: every local one not pushed yet) to POST /remember."""
    cfg = _require()
    items = [store.get(i) for i in ids] if ids else store.unpushed()
    pushed, errors = 0, []
    for m in items:
        if not m:
            continue
        body = {"handle": cfg["handle"], "note": m["note"]}
        if m["tags"]:
            body["tags"] = m["tags"].split(",")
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
    return {"pushed": pushed, "errors": errors, "handle": cfg["handle"]}
