"""Tests for SDK McpClient gateway routing."""

from __future__ import annotations

import pytest

from maeyr.client.mcp import McpClient


def test_mcp_client_headers_identify_maeyr_sdk():
    client = McpClient("mcp_test", client_slug="maeyr_sdk")
    headers = client._headers()
    assert headers["Authorization"] == "Bearer mcp_test"
    assert headers["X-MCP-Client"] == "maeyr-sdk"
    assert headers["User-Agent"].startswith("maeyr/")


def test_mcp_client_gateway_url_scoped():
    client = McpClient(
        "mcp_test",
        base_url="https://api.test",
        agent_alias="github_mcp_agent",
    )
    assert client.gateway_url == "https://api.test/mcp/agents/github_mcp_agent"


@pytest.mark.asyncio
async def test_call_tool_result_exposes_metadata_while_call_tool_preserves_its_return_shape(
    monkeypatch,
):
    from contextlib import asynccontextmanager

    import anyio
    from mcp import types
    from mcp.server import Server
    from mcp.shared.memory import create_client_server_memory_streams

    server = Server("sdk")
    meta = {"maeyr.com/execution": {"input_warnings": ["input 'n': expected integer"]}}

    @server.list_tools()
    async def list_tools():
        return [
            types.Tool(name=name, inputSchema={"type": "object"}) for name in ("clock", "error")
        ]

    @server.call_tool(validate_input=False)
    async def call(name, arguments):
        if name == "error":
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="Approval required")], isError=True
            )
        return types.CallToolResult(content=[], structuredContent={"answer": 42}, _meta=meta)

    @asynccontextmanager
    async def transport(url, *, http_client):
        async with create_client_server_memory_streams() as (client_streams, server_streams):
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(
                    server.run, *server_streams, server.create_initialization_options()
                )
                yield (*client_streams, lambda: None)
                tasks.cancel_scope.cancel()

    monkeypatch.setattr("mcp.client.streamable_http.streamable_http_client", transport)
    client = McpClient("mcp_test")
    outcome = await client.call_tool_result("clock", {"n": "x"})
    assert outcome.structuredContent == {"answer": 42} and outcome.meta == meta
    assert await client.call_tool("clock") == {"answer": 42}
    assert (await client.call_tool_result("error")).isError
    with pytest.raises(RuntimeError, match="Approval required"):
        await client.call_tool("error")
