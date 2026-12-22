"""Local memory store: one SQLite file, WAL, FTS5 keyword search. No network."""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

DEFAULT_DB = Path.home() / ".wingman" / "memory.db"
CHARS_PER_TOKEN = 4  # rough budget estimate; good enough to keep context small
MAX_QUERY_WORDS = 32
LINK_SKEW = timedelta(minutes=2)  # clock difference allowed between this machine and Wingman

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    note        TEXT NOT NULL,
    tags        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'local',   -- 'local' | 'wingman'
    remote_id   INTEGER,                          -- id on the Wingman gateway, once synced
    pushed_at   TEXT,
    push_floor  INTEGER                           -- newest remote id on the handle when pushed
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_memories_remote ON memories(remote_id)
    WHERE remote_id IS NOT NULL;
"""

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
    USING fts5(note, tags, content='memories', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, note, tags) VALUES (new.id, new.note, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, note, tags) VALUES ('delete', old.id, old.note, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, note, tags) VALUES ('delete', old.id, old.note, old.tags);
    INSERT INTO memories_fts(rowid, note, tags) VALUES (new.id, new.note, new.tags);
END;
"""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _norm_tags(tags) -> str:
    if not tags:
        return ""
    if isinstance(tags, str):
        tags = tags.split(",")
    return ",".join(sorted({t.strip().lower() for t in tags if t and t.strip()}))


def _parse_ts(value) -> datetime | None:
    """'2026-12-21T16:31:58Z' (ours) or '2026-12-21 16:28:59' (Wingman, UTC) -> aware datetime."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00").replace(" ", "T", 1))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _like(word: str) -> str:
    return "%" + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 query: each word quoted, OR-joined (BM25 ranks overlap)."""
    words = re.findall(r"\w+", text, flags=re.UNICODE)[:MAX_QUERY_WORDS]
    return " OR ".join(f'"{w}"' for w in words)


def _locked(method):
    """One operation at a time. mcp 2.x runs tool calls on several threads, and they share this
    connection: without the lock, a parallel save can fail or return another memory's id.
    A failed write is rolled back: left open, it would block this server's later saves once
    another app wrote to the same file."""

    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            try:
                return method(self, *args, **kwargs)
            except BaseException:
                self.db.rollback()
                raise

    return call


class Store:
    def __init__(self, path: str | os.PathLike | None = None):
        p = Path(path or os.environ.get("WINGMAN_MEMORY_DB") or DEFAULT_DB).expanduser()
        p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if str(p) != ":memory:":  # a new file is readable by its owner only; an old one is left as is
            os.close(os.open(p, os.O_CREAT | os.O_RDWR, 0o600))
        self.path = p
        self._lock = threading.RLock()  # re-entrant: some operations call others
        self.db = sqlite3.connect(str(p), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(_SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(memories)")}
        if "push_floor" not in cols:  # files made by 0.1.0 before this column existed
            self.db.execute("ALTER TABLE memories ADD COLUMN push_floor INTEGER")
        had_fts = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='memories_fts'").fetchone()
        try:
            self.db.executescript(_FTS)
            if not had_fts:  # rows written before the index existed (e.g. by a build without FTS5)
                self.db.execute("INSERT INTO memories_fts(memories_fts) VALUES('rebuild')")
            self.fts = True
        except sqlite3.OperationalError:  # SQLite built without FTS5: fall back to LIKE
            self.fts = False
        self.db.commit()

    # ── writes ────────────────────────────────────────────────────────────────────────────
    @_locked
    def add(self, note: str, tags=None, *, source="local", remote_id=None, created_at=None) -> dict:
        note = (note or "").strip()
        if not note:
            raise ValueError("note is required")
        cur = self.db.execute(
            "INSERT INTO memories(note, tags, created_at, source, remote_id) VALUES (?,?,?,?,?)",
            (note, _norm_tags(tags), created_at or _now(), source, remote_id),
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    @_locked
    def delete(self, memory_id: int) -> bool:
        cur = self.db.execute("DELETE FROM memories WHERE id=?", (int(memory_id),))
        self.db.commit()
        return cur.rowcount > 0

    @_locked
    def mark_pushed(self, memory_id: int, floor: int | None = None) -> None:
        self.db.execute(
            "UPDATE memories SET pushed_at=?, push_floor=? WHERE id=?", (_now(), floor, int(memory_id))
        )
        self.db.commit()

    @_locked
    def upsert_remote(self, remote_id: int, note: str, tags, created_at: str | None) -> bool:
        """Insert a memory pulled from Wingman unless that remote id is already here. True = new."""
        if self.db.execute("SELECT 1 FROM memories WHERE remote_id=?", (remote_id,)).fetchone():
            return False
        # POST /remember returns no id, so a memory we pushed comes back on the next pull with an
        # id we have never seen: link it to the pushed local copy instead of storing it twice.
        # Only a remote copy created after our push can be ours. push() records the newest remote id
        # on the handle just before sending (push_floor), so a higher id is newer whatever the
        # clocks say; an older note with the same text came from elsewhere and stays its own memory.
        # Rows pushed without a floor fall back to comparing times, allowing some clock skew.
        saved = _parse_ts(created_at)
        mine = None
        for row in self.db.execute(
            "SELECT id, pushed_at, push_floor FROM memories WHERE source='local' "
            "AND pushed_at IS NOT NULL AND remote_id IS NULL AND note=? ORDER BY id",
            ((note or "").strip(),),
        ):
            if row["push_floor"] is not None:
                ours = remote_id > row["push_floor"]
            else:
                pushed = _parse_ts(row["pushed_at"])
                ours = saved is not None and pushed is not None and saved >= pushed - LINK_SKEW
            if ours:
                mine = row
                break
        if mine:
            self.db.execute("UPDATE memories SET remote_id=? WHERE id=?", (remote_id, mine["id"]))
            self.db.commit()
            return False
        self.add(note, tags, source="wingman", remote_id=remote_id, created_at=created_at)
        return True

    # ── reads ─────────────────────────────────────────────────────────────────────────────
    @_locked
    def get(self, memory_id: int) -> dict | None:
        row = self.db.execute("SELECT * FROM memories WHERE id=?", (int(memory_id),)).fetchone()
        return _row(row) if row else None

    @_locked
    def list(self, limit: int = 20, tag: str | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        if tag:
            t = _norm_tags(tag)
            rows = self.db.execute(
                "SELECT * FROM memories WHERE instr(','||tags||',', ?) > 0 ORDER BY id DESC LIMIT ?",
                (f",{t},", limit),
            )
        else:
            rows = self.db.execute("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(r) for r in rows]

    @_locked
    def unpushed(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM memories WHERE source='local' AND pushed_at IS NULL ORDER BY id"
        )
        return [_row(r) for r in rows]

    @_locked
    def search(self, query: str, limit: int = 10, token_budget: int = 1000) -> list[dict]:
        limit = max(1, min(int(limit), 100))
        q = _fts_query(query or "")
        if not q:
            return []
        if self.fts:
            rows = self.db.execute(
                "SELECT m.* FROM memories_fts f JOIN memories m ON m.id=f.rowid "
                "WHERE memories_fts MATCH ? ORDER BY bm25(memories_fts) LIMIT ?",
                (q, limit),
            )
        else:
            words = re.findall(r"\w+", query)[:MAX_QUERY_WORDS]
            where = " OR ".join("note LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\'" for _ in words)
            args = [a for w in words for a in (_like(w), _like(w))]
            rows = self.db.execute(
                f"SELECT * FROM memories WHERE {where} ORDER BY id DESC LIMIT ?", (*args, limit)
            )
        return _within_budget([_row(r) for r in rows], token_budget)

    @_locked
    def context(self, token_budget: int = 800) -> str:
        """Newest memories first, as compact lines, cut to the token budget: a cold-start handoff."""
        items = _within_budget(self.list(limit=200), token_budget)
        lines = [f"- [{m['id']}] {m['note']}" + (f" (tags: {m['tags']})" if m["tags"] else "") for m in items]
        return "\n".join(lines) if lines else "(no memories yet)"

    @_locked
    def stats(self) -> dict:
        n = self.db.execute("SELECT count(*) FROM memories").fetchone()[0]
        unpushed = len(self.unpushed())
        return {"path": str(self.path), "memories": n, "unpushed_local": unpushed, "fts5": self.fts}


def _row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["tags"] = d.get("tags") or ""
    return d


def _within_budget(items: list[dict], token_budget: int) -> list[dict]:
    budget = max(1, int(token_budget)) * CHARS_PER_TOKEN
    out, used = [], 0
    for m in items:
        cost = len(m["note"]) + len(m["tags"]) + 16
        if out and used + cost > budget:
            break
        if not out and cost > budget:  # one oversized memory: cut it to fit instead of overflowing
            m = dict(m, note=m["note"][: max(0, budget - len(m["tags"]) - 17)] + "…", truncated=True)
            cost = budget
        out.append(m)
        used += cost
    return out
