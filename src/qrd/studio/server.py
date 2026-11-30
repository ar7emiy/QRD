"""Serve the Studio over A2A, like the lab: HTTPS with its own certificate from the local CA."""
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

from qrd.ledger import Ledger
from qrd.llm.guard import SpendGuard
from qrd.settings import load
from qrd.studio import agent as studio_agent


def create_app():
    s = load()
    ledger = Ledger(s.ledger_path)
    root = studio_agent.build(s, ledger)
    runner = Runner(app=App(name="studio", root_agent=root, plugins=[SpendGuard(s, ledger)]),
                    session_service=InMemorySessionService())
    public = urlparse(os.environ.get("QRD_STUDIO_PUBLIC_URL", "http://localhost:8202"))
    return to_a2a(root, host=public.hostname, port=public.port or 443, protocol=public.scheme, runner=runner)


def main() -> None:
    ssl = {}
    if tls_dir := os.environ.get("QRD_TLS_DIR"):
        from qrd import tls
        host = urlparse(os.environ.get("QRD_STUDIO_PUBLIC_URL", "http://localhost:8202")).hostname
        paths = tls.ensure(Path(tls_dir), [host, "localhost"], name="studio")
        ssl = {"ssl_certfile": str(paths["cert"]), "ssl_keyfile": str(paths["key"])}
    uvicorn.run(BearerAuth(create_app()), host="0.0.0.0", port=int(os.environ.get("PORT", "8202")), **ssl)


if __name__ == "__main__":
    main()
