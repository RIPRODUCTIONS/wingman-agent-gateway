# Do not publish `server.json` from this directory

`server.json` here is an old copy, **version 1.5.1**, of the gateway's entry in the Official MCP Registry
(`com.wingmanprotocol.agent/gateway`). On 2026-12-24 the registry's latest version was **1.7.1**, and that entry
points to `https://agent.wingmanprotocol.com/mcp`; this file still names an older address.

The current file is kept with the hosted service, outside this repository. This copy is kept only for reference.

`local-memory/server.json` is a different entry (`io.github.RIPRODUCTIONS/wingman-memory`). That one is current, and
the `publish-local-memory` workflow publishes it.
