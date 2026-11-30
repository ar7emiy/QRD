# Model Context Protocol (MCP) in this project

MCP standardizes how an agent discovers and calls tools that live in another process. A server lists
tools with JSON schemas; any MCP client (ADK, Claude, an IDE) can call them.

## Two servers

| Server | File | Tools | Who uses them |
|---|---|---|---|
| Data | [src/qrd/servers/data_mcp.py](../../src/qrd/servers/data_mcp.py) | `list_datasets`, `describe_dataset` | Spec Writer |
| Backtest | [src/qrd/servers/backtest_mcp.py](../../src/qrd/servers/backtest_mcp.py) | `list_strategy_families`, `validate_spec`, `run_study` | Spec Writer (first three), Quant Lab (`run_study` only) |

Agents connect with ADK's `McpToolset` and a `tool_filter`, so each agent sees only the tools it needs:
the Spec Writer cannot run studies, and the lab cannot edit specs.

## Details that matter

- **mcp 2.x renamed `FastMCP` to `MCPServer`** (`from mcp.server.mcpserver import MCPServer`). Many tutorials
  still show v1 imports.
- **Transport:** streamable HTTP, stateless, JSON responses: each call is an independent HTTP request,
  which scales and restarts cleanly in containers.
- **DNS-rebinding protection stays on**, with an explicit allow-list of host names
  ([src/qrd/servers/common.py](../../src/qrd/servers/common.py)). Turning it off is the common shortcut.
- **Tools return descriptions, not raw data.** The model never receives price series; it gets date ranges,
  timing rules and rights notes. That keeps prompts small and licensed data out of model providers.
- **`run_study` takes a hash, not a spec.** A model could garble a long JSON argument; a hash either matches
  a frozen spec in the ledger or the call fails.
- **No authentication yet.** Fine on a private Docker network with loopback-only ports; required before any
  cloud exposure.

## Try it

```powershell
python -m qrd.servers.backtest_mcp     # in one terminal
npx @modelcontextprotocol/inspector     # in another; connect to http://localhost:8102/mcp
```
