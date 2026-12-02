import hashlib
import hmac
import json

import httpx
import pytest

from maeyr import MaeyrClient


@pytest.mark.asyncio
@pytest.mark.parametrize("auth", ["token", "signature"])
async def test_webhook_auth_matches_wire_body_on_all_routes(monkeypatch, auth):
    payload = {"city": "Zürich"}
    paths = []

    def receive(request: httpx.Request):
        paths.append(request.url.path)
        body = request.read()
        if request.method == "POST":
            assert json.loads(body) == payload
        else:
            assert body == b""
        if auth == "signature":
            digest = hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
            assert request.headers["X-Webhook-Signature"] == f"sha256={digest}"
            assert int(request.headers["X-Webhook-Timestamp"]) > 0
            assert "Authorization" not in request.headers
        else:
            assert request.headers["Authorization"] == "Bearer test-token"
        if request.url.path.endswith("/stream"):
            return httpx.Response(200, content=b'data: {"done":true}\n\n')
        return httpx.Response(200, json={"ok": True})

    client_class = httpx.AsyncClient
    transport = httpx.MockTransport(receive)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client_class(transport=transport, **kw))
    options = (
        {"webhook_secret": "test-secret"}
        if auth == "signature"
        else {"webhook_token": "test-token"}
    )
    hooks = MaeyrClient.webhook("TR-test", base_url="https://sdk.test", **options)
    assert await hooks.invoke(payload) == {"ok": True}
    assert [event async for event in hooks.stream(payload)] == [{"done": True}]
    assert await hooks.health() == {"ok": True}
    assert [path.rsplit("/", 1)[-1] for path in paths] == ["TR-test", "stream", "health"]
