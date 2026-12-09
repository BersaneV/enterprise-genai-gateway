"""Slice 4: the MCP servers keep no state between requests. The 2026-07-28 protocol has no sessions,
so only a client of the older handshake can tell: with `stateless_http` it gets no session id."""

from __future__ import annotations

import asyncio

import httpx
from doubles_agents import serve
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import MCPServer

from genai_platform.presentation.mcp import asgi


def _session_ids(app: object) -> list[str | None]:
    seen: list[str | None] = []

    async def record(response: httpx.Response) -> None:
        seen.append(response.headers.get("mcp-session-id"))

    async def run(url: str) -> str:
        http = httpx.AsyncClient(event_hooks={"response": [record]})
        transport = streamable_http_client(url + "/mcp", http_client=http)  # type: ignore[arg-type]
        async with Client(transport, mode="legacy") as client:
            return str((await client.call_tool("ping", {})).content[0].text)  # type: ignore[union-attr]

    with serve(app) as url:
        assert asyncio.run(run(url)) == "pong"
    return seen


def _server() -> MCPServer:
    server = MCPServer("t")

    @server.tool()
    def ping() -> str:
        return "pong"

    return server


def test_the_servers_are_stateless_even_for_a_handshake_client() -> None:
    assert seen_none(_session_ids(asgi(_server())))


def test_the_flag_is_what_makes_the_difference() -> None:
    stateful = _session_ids(_server().streamable_http_app(stateless_http=False))
    assert not seen_none(stateful), (
        "a stateful server hands out a session id, so this test can tell"
    )


def seen_none(ids: list[str | None]) -> bool:
    return bool(ids) and all(i is None for i in ids)
