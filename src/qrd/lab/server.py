"""Serve the Quant Lab over A2A (agent card at /.well-known/agent-card.json).

With QRD_TLS_DIR set (Docker Compose), the lab serves HTTPS using a certificate from
the local CA in qrd.tls, because ADK's A2A client requires HTTPS for non-loopback peers.
"""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlparse

from google.adk.a2a.utils.agent_to_a2a import to_a2a
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
import uvicorn

from qrd.servers.auth import BearerAuth

from qrd.lab import agent as lab_agent
from qrd.ledger import Ledger
from qrd.llm.guard import SpendGuard
from qrd.settings import load


def create_app():
    s = load()
    root = lab_agent.build(s)
    runner = Runner(app=App(name="quant_lab", root_agent=root,
                            plugins=[SpendGuard(s, Ledger(s.ledger_path))]),
                    session_service=InMemorySessionService())
    public = urlparse(s.lab_public_url)   # the address other services use to reach us
    return to_a2a(root, host=public.hostname, port=public.port or 443, protocol=public.scheme,
                  runner=runner)


def main() -> None:
    s = load()
    ssl = {}
    if tls_dir := os.environ.get("QRD_TLS_DIR"):
        from qrd import tls
        paths = tls.ensure(Path(tls_dir), [urlparse(s.lab_public_url).hostname, "localhost"], name="lab")
        ssl = {"ssl_certfile": str(paths["cert"]), "ssl_keyfile": str(paths["key"])}
    uvicorn.run(BearerAuth(create_app()), host="0.0.0.0", port=int(os.environ.get("PORT", "8201")), **ssl)


if __name__ == "__main__":
    main()
