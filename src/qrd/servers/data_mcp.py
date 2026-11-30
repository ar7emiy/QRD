"""Data MCP server: tells agents which datasets exist and what they can (not) support.

Agents never receive raw price series through this server; they get descriptions,
date ranges, timing rules and rights notes, which is what a spec needs.
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer

from qrd.data import datasets
from qrd.servers.common import serve
from qrd.settings import load

server = MCPServer(name="qrd-data", instructions="Dataset catalog for the research desk.")


@server.tool()
def list_datasets() -> dict:
    """List datasets the backtest engine can use, with columns, timing and rights notes."""
    return {"datasets": [{"name": k, **v} for k, v in datasets.CATALOG.items()]}


@server.tool()
def describe_dataset(name: str) -> dict:
    """Load a dataset (downloading on first use) and return its date range, size and hash."""
    s = load()
    return datasets.load(name, s.datasets_dir, s.data_mode).describe()


def main() -> None:
    serve(server, 8101)


if __name__ == "__main__":
    main()
