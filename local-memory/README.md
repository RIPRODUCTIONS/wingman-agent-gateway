# wingman-memory: local-first memory for AI agents

<!-- mcp-name: io.github.RIPRODUCTIONS/wingman-memory -->

An MCP server over stdio that gives your agent durable memory in **one SQLite file on your machine**. It works offline and needs no account. Nothing leaves the machine unless you turn sync on.

- **Local by default.** Memories live in `~/.wingman/memory.db` (or `WINGMAN_MEMORY_DB`). A new file is readable only by your user. Quit the apps using it first, then copy it to back it up, or delete it to forget everything.
- **Keyword search.** BM25 search over SQLite FTS5, with a token budget so results don't flood the context window.
- **Optional sync.** If you have a [Wingman Protocol](https://wingmanprotocol.com) handle, `wingman_pull` copies every memory the handle holds (`GET /remember/{handle}`), and `wingman_push` sends the local ones you choose to `POST /remember`. Use this when you want the same memory on another machine or for another agent. A handle keeps its newest 50 memories; `wingman_push` holds back anything that would push an older one off, and says so. Sync runs only when you call one of these tools.

## Install

```bash
pipx install wingman-memory
```

### Claude Code
```bash
claude mcp add wingman-memory -- wingman-memory
```

### Cursor / Claude Desktop (`mcp.json` / `claude_desktop_config.json`)
```json
{ "mcpServers": { "wingman-memory": { "command": "wingman-memory" } } }
```

## Tools

| Tool | What it does | Network |
|---|---|---|
| `remember(note, tags?)` | Save a memory | none |
| `search(query, limit?, token_budget?)` | BM25 keyword search | none |
| `recent(limit?, tag?)` | Newest memories, optionally one tag | none |
| `get(memory_id)` / `forget(memory_id)` | Read or delete one memory | none |
| `context(token_budget?)` | A compact cold-start handoff, newest first | none |
| `memory_stats()` | File path, counts, whether sync is configured | none |
| `wingman_pull()` | Copy your handle's memories into the local file | only with sync on |
| `wingman_push(memory_ids?)` | Send local memories to your handle (default: those not pushed yet) | only with sync on |

## Stay local, or resume from Wingman

| | Stay local | Also resume from Wingman |
|---|---|---|
| Setup | Nothing | Set `WINGMAN_HANDLE` and `WINGMAN_SECRET` in the server's env |
| Where memory lives | The SQLite file only | The SQLite file, plus copies you push to your handle |
| Works offline | Yes | Yes, except pull and push |
| Other devices and agents | No | Yes: the handle's memories (newest 50), and the newest 10 in `GET /resume` |

A free handle: `POST https://agent.wingmanprotocol.com/agents/register` (see [/start](https://wingmanprotocol.com/start)).
- **The secret:** it is sent only as an `Authorization: Bearer` header to `WINGMAN_BASE_URL` (default `https://agent.wingmanprotocol.com`), which must be https, or plain http to localhost for testing. Redirects are refused rather than followed, so the header never goes to another host. The secret never appears in a tool result or error message.
- **Forget:** `forget` deletes only the local copy. A memory already pushed stays on your handle (the gateway has no delete for these notes today; a handle drops its oldest only when a 51st arrives), and the next `wingman_pull` brings it back.
- **Sync safety:** `wingman_pull` and `wingman_push` refuse a handle that is not registered (anyone can read and write it), and `wingman_push` holds back what would push a memory off a full handle. Another device writing at the same moment can still push one off. The gateway keeps the first 120 characters of a note's tags.
- **Push:** by default only local memories not pushed yet go. Naming ids skips memories that came from Wingman or were already pushed, unless you pass `force: true`. Two apps pushing at the same moment can send a memory twice.

## Develop

```bash
cd local-memory && python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]" && pytest -q && ruff check .   # or, from the repository root: scripts/check.sh
```
