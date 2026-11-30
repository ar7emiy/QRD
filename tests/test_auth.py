"""Service token middleware: every request needs the token, except the public A2A agent card."""
import asyncio

from qrd.servers.auth import BearerAuth


async def ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def call(app, path, auth=None):
    sent = []
    headers = [(b"authorization", auth.encode())] if auth else []

    async def send(msg):
        sent.append(msg)

    async def receive():
        return {"type": "http.request", "body": b""}
    asyncio.run(app({"type": "http", "path": path, "headers": headers}, receive, send))
    return sent[0]["status"]


def test_token_required_except_agent_card():
    app = BearerAuth(ok_app, expected="s3cret")
    assert call(app, "/mcp") == 401
    assert call(app, "/mcp", "Bearer wrong") == 401
    assert call(app, "/mcp", "Bearer s3cret") == 200
    assert call(app, "/.well-known/agent-card.json") == 200


def test_open_when_no_token_configured():
    assert call(BearerAuth(ok_app, expected=""), "/mcp") == 200
