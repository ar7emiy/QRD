"""Shared MCP server settings."""
from __future__ import annotations

import os

from mcp.server.transport_security import TransportSecuritySettings


def transport_security() -> TransportSecuritySettings:
    """Keep DNS-rebinding protection on; allow only the hostnames we deploy under."""
    hosts = os.environ.get("QRD_MCP_ALLOWED_HOSTS",
                           "localhost:*,127.0.0.1:*,data-mcp:*,backtest-mcp:*").split(",")
    return TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                     allowed_hosts=[h.strip() for h in hosts if h.strip()])


def serve(server, default_port: int) -> None:
    """Run an MCP server over streamable HTTP, behind the service-token check."""
    import uvicorn
    from qrd.servers.auth import BearerAuth
    app = server.streamable_http_app(json_response=True, stateless_http=True,
                                     transport_security=transport_security(), host="0.0.0.0")
    uvicorn.run(BearerAuth(app), host="0.0.0.0", port=int(os.environ.get("PORT", str(default_port))))
