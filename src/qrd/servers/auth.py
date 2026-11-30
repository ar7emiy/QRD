"""Service-to-service authentication: one shared bearer token per environment.

Every MCP server and A2A service checks `Authorization: Bearer <QRD_INTERNAL_TOKEN>`; every caller
sends it. The token is a secret like the API keys (in .env, a Kubernetes Secret, or Secret Manager)
and differs per environment. Without a token set, services run open and say so in their log, which
is only acceptable on a laptop. A2A agent cards stay public: publishing the card is how A2A peers
discover a service, and it contains no data.

On a cloud platform this is the first layer; the next is workload identity (each service gets its
own identity and the platform signs short-lived tokens), which removes the shared secret.
"""
from __future__ import annotations

import hmac
import logging
import os

log = logging.getLogger("qrd.auth")
OPEN_PATHS = ("/.well-known/agent-card.json", "/.well-known/agent.json")


def token() -> str | None:
    return os.environ.get("QRD_INTERNAL_TOKEN") or None


def client_headers() -> dict[str, str]:
    t = token()
    return {"Authorization": f"Bearer {t}"} if t else {}


class BearerAuth:
    """ASGI middleware: reject requests without the shared token (except the public agent card)."""

    def __init__(self, app, expected: str | None = None, open_paths: tuple[str, ...] = OPEN_PATHS):
        self.app, self.expected, self.open_paths = app, expected if expected is not None else token(), open_paths
        if not self.expected:
            log.warning("QRD_INTERNAL_TOKEN is not set: this service accepts unauthenticated requests")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.expected or scope.get("path") in self.open_paths:
            return await self.app(scope, receive, send)
        headers = dict(scope.get("headers") or [])
        got = headers.get(b"authorization", b"").decode("latin-1")
        if hmac.compare_digest(got, f"Bearer {self.expected}"):
            return await self.app(scope, receive, send)
        await send({"type": "http.response.start", "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")]})
        await send({"type": "http.response.body", "body": b'{"error": "missing or wrong service token"}'})


def a2a_client(timeout: float):
    """HTTP client for calling A2A services with the token (TLS trust comes from SSL_CERT_FILE)."""
    import ssl
    import httpx
    ca = os.environ.get("SSL_CERT_FILE")
    verify = ssl.create_default_context(cafile=ca) if ca else True
    return httpx.AsyncClient(headers=client_headers(), timeout=httpx.Timeout(timeout), verify=verify)
