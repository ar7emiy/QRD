"""Sandbox service: runs agent-written strategy code for the desk and the backtest server.

Deployed apart from everything else: no API keys (only the service token), no data volume, no
outbound network, read-only filesystem, no capabilities (see docker-compose.yml and k8s). One request
= one fresh worker process with limits. At most two run at once; the rest wait.
"""
from __future__ import annotations

import asyncio
import json
import os

from qrd.sandbox.runner import run_request

MAX_BODY = 32 * 1024 * 1024
_slots = asyncio.Semaphore(2)


async def _send(send, status: int, body: dict) -> None:
    data = json.dumps(body).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(data)).encode())]})
    await send({"type": "http.response.body", "body": data})


async def app(scope, receive, send):
    if scope["type"] != "http":
        return
    if scope["path"] == "/healthz" and scope["method"] == "GET":
        return await _send(send, 200, {"ok": True})
    if scope["path"] != "/run" or scope["method"] != "POST":
        return await _send(send, 404, {"error": "POST /run or GET /healthz"})
    body, more = b"", True
    while more:
        msg = await receive()
        body += msg.get("body", b"")
        more = msg.get("more_body", False)
        if len(body) > MAX_BODY:
            return await _send(send, 413, {"error": "request too large"})
    try:
        req = json.loads(body)
        req["timeout"] = max(5, min(int(req.get("timeout", 120)), 600))
    except (ValueError, TypeError):
        return await _send(send, 400, {"error": "body must be JSON"})
    async with _slots:
        reply = await asyncio.to_thread(run_request, req)
    await _send(send, 200, reply)


def main() -> None:
    import uvicorn
    from qrd.servers.auth import BearerAuth
    uvicorn.run(BearerAuth(app, open_paths=("/healthz",)), host="0.0.0.0",
                port=int(os.environ.get("PORT", "8301")), log_level="warning")


if __name__ == "__main__":
    main()
