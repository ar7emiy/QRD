"""Quant Lab: a separate service the desk reaches over A2A.

Its model only routes: it finds the spec hash in the request and calls the backtest
MCP server's ``run_study`` tool. The verdict comes from code inside that server.
"""
from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset

from qrd.llm import router
from qrd.settings import Settings

INSTRUCTION = """You are the Quant Lab. Requests contain a line `spec_hash: <64 hex characters>`.

1. Call the `run_study` tool exactly once, passing that spec_hash unchanged.
2. Reply with the first line exactly `STUDY <study_id> VERDICT <verdict>` using the tool's values,
   then at most three short lines restating the tool's reasons. Do not add opinions, advice or
   numbers the tool did not return.
3. If the tool returns an error, reply `ERROR <the error text>` and nothing else.
If the request has no spec_hash, reply `ERROR no spec_hash in request`."""


def build(settings: Settings) -> LlmAgent:
    return LlmAgent(
        name="quant_lab",
        description="Runs frozen research specs through the deterministic backtest and verdict gate.",
        model=router.build(router.model_for_role("lab")),
        instruction=INSTRUCTION,
        tools=[McpToolset(connection_params=StreamableHTTPConnectionParams(
            url=settings.backtest_mcp_url, timeout=30, sse_read_timeout=900),
            tool_filter=["run_study"])],
    )
