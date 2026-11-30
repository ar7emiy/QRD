"""Quant Lab: a separate service the desk reaches over A2A.

Its model only routes: it finds the spec hash in the request and calls the backtest
MCP server's ``run_study`` tool. The verdict comes from code inside that server.
"""
from __future__ import annotations

import re

from google.adk.agents import LlmAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset

from qrd.llm import router
from qrd.servers.auth import client_headers
from qrd.settings import Settings

INSTRUCTION = """You are the Quant Lab. Requests contain a line `spec_hash: <64 hex characters>`.

1. Call the `run_study` tool exactly once, passing that spec_hash unchanged.
2. Reply with the first line exactly `STUDY <study_id> VERDICT <verdict>` using the tool's values,
   then at most three short lines restating the tool's reasons. Do not add opinions, advice or
   numbers the tool did not return.
3. If the tool returns an error, reply `ERROR <the error text>` and nothing else.
If the request has no spec_hash, reply `ERROR no spec_hash in request`."""


def _scope_by_spec(callback_context: CallbackContext):
    """Name this session after the spec it runs, for the cost log and for recordings."""
    content = callback_context.user_content
    text = " ".join(p.text or "" for p in (content.parts if content and content.parts else []))
    m = re.search(r"[0-9a-f]{64}", text)
    if m and "replay_scope" not in callback_context.state:
        callback_context.state["replay_scope"] = f"lab-{m.group(0)[:12]}"
        callback_context.state["run_id"] = f"lab:{m.group(0)[:12]}"
    return None


def build(settings: Settings) -> LlmAgent:
    return LlmAgent(
        name="quant_lab",
        description="Runs frozen research specs through the deterministic backtest and verdict gate.",
        model=router.build(router.model_for_role("lab")), generate_content_config=router.generate_config("lab"),
        instruction=INSTRUCTION,
        before_agent_callback=_scope_by_spec,
        tools=[McpToolset(connection_params=StreamableHTTPConnectionParams(
            url=settings.backtest_mcp_url, timeout=30, sse_read_timeout=900, headers=client_headers()),
            tool_filter=["run_study"])],
    )
