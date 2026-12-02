"""Tests for Maeyr MCP gateway stdio proxy helpers."""

from __future__ import annotations

import pytest

from maeyr.mcp_bridge.gateway import resolve_gateway_url, resolve_mcp_token


def test_resolve_gateway_url_default():
    assert resolve_gateway_url() == "https://api.maeyr.com/mcp"


def test_resolve_gateway_url_with_agent_alias():
    url = resolve_gateway_url(base_url="https://api.test", agent_alias="my_agent")
    assert url == "https://api.test/mcp/agents/my_agent"


def test_resolve_gateway_url_explicit_override():
    assert (
        resolve_gateway_url(gateway_url="https://custom.example/mcp/")
        == "https://custom.example/mcp"
    )


def test_resolve_mcp_token_from_explicit():
    assert resolve_mcp_token("mcp_test_token") == "mcp_test_token"


def test_resolve_mcp_token_missing(monkeypatch):
    monkeypatch.delenv("MAEYR_MCP_TOKEN", raising=False)
    with pytest.raises(ValueError, match="MCP token required"):
        resolve_mcp_token(None)


@pytest.mark.asyncio
async def test_real_stdio_bridge_preserves_guidance_runtime_validation_and_error(monkeypatch):
    from contextlib import asynccontextmanager
    from functools import partial

    import anyio
    from mcp import ClientSession, types
    from mcp.server import Server
    from mcp.shared.memory import create_client_server_memory_streams

    from maeyr.mcp_bridge.gateway import run_stdio_gateway_proxy

    upstream = Server("project", instructions="Use each agent's guidance.")
    observed = []

    @upstream.list_tools()
    async def list_tools():
        return [
            types.Tool(
                name="clock",
                description="Use UTC.",
                inputSchema={
                    "type": "object",
                    "properties": {"offset": {"type": "integer"}},
                },
            )
        ]

    @upstream.call_tool(validate_input=False)
    async def call_tool(name, arguments):
        observed.append((name, arguments))
        if arguments.get("offset") == "lenient":
            return types.CallToolResult(
                content=[types.TextContent(type="text", text="ok")],
                structuredContent={"answer": 42},
                _meta={
                    "maeyr.com/execution": {"input_warnings": ["input 'offset': expected integer"]}
                },
            )
        return types.CallToolResult(
            content=[types.TextContent(type="text", text="Approval required.")], isError=True
        )

    async with create_client_server_memory_streams() as (up_client, up_server):
        async with create_client_server_memory_streams() as (local_client, stdio):

            @asynccontextmanager
            async def remote_transport(url, *, http_client):
                assert url == "https://example.test/mcp"
                yield (*up_client, lambda: None)

            @asynccontextmanager
            async def local_transport():
                yield stdio

            monkeypatch.setattr(
                "mcp.client.streamable_http.streamable_http_client", remote_transport
            )
            monkeypatch.setattr("mcp.server.stdio.stdio_server", local_transport)
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(
                    partial(upstream.run, *up_server, upstream.create_initialization_options())
                )
                tasks.start_soon(
                    partial(
                        run_stdio_gateway_proxy,
                        gateway_url="https://example.test/mcp",
                        mcp_token="test",
                    )
                )
                async with ClientSession(*local_client) as session:
                    init = await session.initialize()
                    assert init.instructions == "Use each agent's guidance."
                    tools = await session.list_tools()
                    assert tools.tools[0].description == "Use UTC."
                    result = await session.call_tool("clock", {"offset": "2"})
                    assert result.isError and result.content[0].text == "Approval required."
                    success = await session.call_tool("clock", {"offset": "lenient"})
                    assert success.structuredContent == {"answer": 42} and not success.isError
                    assert success.meta == {
                        "maeyr.com/execution": {
                            "input_warnings": ["input 'offset': expected integer"]
                        }
                    }
                    assert observed == [
                        ("clock", {"offset": "2"}),
                        ("clock", {"offset": "lenient"}),
                    ]
                tasks.cancel_scope.cancel()
