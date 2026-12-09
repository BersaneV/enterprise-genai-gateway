"""MCP server `docs-search`: search of the indexed corpus, read-only and stateless (target: Lambda).

The caller's role comes from the `x-gateway-role` header (stand-in for a verified identity claim;
production authentication is out of scope) and defaults to the least privileged role. Every
query and every passage passes the guardrails inside SearchDocuments.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field

from genai_platform.application.agents import SearchDocuments

ROLE_HEADER = "x-gateway-role"
DEFAULT_ROLE = "employee"


def create_docs_search(search: SearchDocuments) -> MCPServer:
    server = MCPServer(
        "docs-search",
        instructions="Search company policies and security controls; hits cite their document.",
    )

    @server.tool()
    async def search_documents(
        query: Annotated[str, Field(min_length=1, max_length=1000, description="What to look for")],
        ctx: Context,
        top_k: Annotated[int, Field(ge=1, le=10, description="How many passages")] = 5,
    ) -> dict[str, Any]:
        """Search the indexed policies and NIST SP 800-53 controls. Returns passages with the
        document id, domain and version; `blocked` is true if the query was refused."""
        request = ctx.request_context.request
        role = (
            request.headers.get(ROLE_HEADER, DEFAULT_ROLE) if request is not None else DEFAULT_ROLE
        )
        outcome = await anyio.to_thread.run_sync(
            lambda: search.execute(query, role=role, top_k=top_k)
        )
        return {
            "hits": [asdict(hit) for hit in outcome.hits],
            "blocked": outcome.blocked,
            "reason": outcome.reason,
        }

    return server
