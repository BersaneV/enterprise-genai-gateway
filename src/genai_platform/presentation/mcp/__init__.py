"""MCP servers (mcp 2.3, MCPServer) that expose platform use cases as tools to agents."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette


def asgi(server: MCPServer) -> Starlette:
    """The server as a stateless streamable-HTTP ASGI app: no session survives a request, so any
    replica (or Lambda container behind a function URL) can answer any call."""
    return server.streamable_http_app(stateless_http=True)
