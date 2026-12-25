"""stdio MCP server: local-first memory, with optional sync to a Wingman Protocol handle."""

from __future__ import annotations

import threading

try:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server

from . import sync
from .store import Store

mcp = _Server(
    "wingman-memory",
    instructions=(
        "Local-first memory in one SQLite file on this machine. remember/search/recent/get/forget/"
        "context never touch the network. wingman_pull and wingman_push sync with a Wingman "
        "Protocol handle only when WINGMAN_HANDLE and WINGMAN_SECRET are set."
    ),
)
_store: Store | None = None
_store_lock = threading.Lock()
_sync_lock = threading.Lock()  # two pushes at once would send the same memory twice


def store() -> Store:
    global _store
    with _store_lock:
        if _store is None:
            _store = Store()
        return _store


@mcp.tool()
def remember(note: str, tags: list[str] | None = None) -> dict:
    """Save a memory locally. Tags are optional labels for filtering."""
    return store().add(note, tags)


@mcp.tool()
def search(query: str, limit: int = 10, token_budget: int = 1000) -> list[dict]:
    """Keyword search (BM25) over your memories, cut to a token budget."""
    return store().search(query, limit, token_budget)


@mcp.tool()
def recent(limit: int = 20, tag: str | None = None) -> list[dict]:
    """The newest memories, optionally only those with one tag."""
    return store().list(limit, tag)


@mcp.tool()
def get(memory_id: int) -> dict:
    """One memory by id."""
    m = store().get(memory_id)
    return m or {"error": f"no memory {memory_id}"}


@mcp.tool()
def forget(memory_id: int) -> dict:
    """Delete one memory from the local file. It is not deleted on Wingman, so if it was synced
    the next wingman_pull brings it back."""
    return {"deleted": store().delete(memory_id), "id": memory_id}


@mcp.tool()
def context(token_budget: int = 800) -> str:
    """A compact cold-start handoff: newest memories first, within the token budget."""
    return store().context(token_budget)


@mcp.tool()
def memory_stats() -> dict:
    """Where the file is, how many memories it holds, and whether sync is configured."""
    s = store().stats()
    try:
        s["sync_configured"] = sync.config() is not None
    except sync.SyncNotConfigured as e:
        s["sync_configured"] = False
        s["sync_problem"] = str(e)
    return s


@mcp.tool()
def wingman_pull() -> dict:
    """Copy every memory your Wingman handle holds (GET /remember/{handle}, at most 50) into the
    local file. Needs
    WINGMAN_HANDLE and WINGMAN_SECRET."""
    try:
        with _sync_lock:
            return sync.pull(store())
    except (sync.SyncNotConfigured, RuntimeError) as e:
        return {"error": str(e)}


@mcp.tool()
def wingman_push(memory_ids: list[int] | None = None, force: bool = False) -> dict:
    """Send local memories to your Wingman handle (POST /remember). Default: every local memory
    not pushed yet (an empty list sends nothing). Given ids, memories that came from Wingman or were already pushed are skipped
    unless force is true. The handle keeps its newest 50 memories, so anything that would push an
    older one off is held back and reported, never sent. Needs WINGMAN_HANDLE and WINGMAN_SECRET."""
    try:
        with _sync_lock:
            return sync.push(store(), memory_ids, force=force)
    except (sync.SyncNotConfigured, RuntimeError) as e:
        return {"error": str(e)}


def main() -> None:
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
