"""MCP server `enterprise-tools`: the compliance database (text-to-SQL, read-only role) and the
legacy ticket system (target: ECS). `create_ticket` runs only with the token a human approval
produced for exactly these arguments, so the server stays safe even if an agent skips the step."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any, Literal

import anyio.to_thread
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field

from genai_platform.application.governance import AnswerWithSql, SqlRejectedError
from genai_platform.application.ports import AccessDeniedError, LegacyError, TicketSystem
from genai_platform.domain.agents import (
    APPROVAL_FIELD,
    TicketDraft,
    approval_id_of,
    verify_approval_token,
)
from genai_platform.presentation.mcp.docs_search import DEFAULT_ROLE, ROLE_HEADER


def create_enterprise_tools(
    *, sql: AnswerWithSql | None, tickets: TicketSystem, approval_secret: bytes
) -> MCPServer:
    server = MCPServer(
        "enterprise-tools",
        instructions="Query the compliance database; create legacy tickets (human approval).",
    )

    if sql is not None:

        @server.tool()
        async def query_compliance_db(
            question: Annotated[str, Field(min_length=1, max_length=1000)],
            ctx: Context,
        ) -> dict[str, Any]:
            """Answer a question about NIST security controls or the records retention schedule from
            the database: the model writes one SELECT that runs as a read-only role, and only over
            the tables the caller's role may read."""
            request = ctx.request_context.request
            role = request.headers.get(ROLE_HEADER, DEFAULT_ROLE) if request else DEFAULT_ROLE
            try:
                answer = await anyio.to_thread.run_sync(
                    lambda: sql.execute(
                        question, roles=frozenset(role.split(",")), subject=f"role:{role}"
                    )
                )
            except AccessDeniedError as error:
                raise ToolError(f"not permitted: {error}") from error
            except SqlRejectedError as error:
                raise ToolError(f"the question was refused: {error.reason}") from error
            return {"sql": answer.sql, "columns": answer.columns, "rows": answer.rows}

    @server.tool()
    async def create_ticket(
        title: Annotated[str, Field(min_length=1, max_length=200)],
        description: Annotated[str, Field(min_length=1, max_length=4000)],
        severity: Literal["low", "medium", "high"],
        approval_token: Annotated[
            str,
            Field(description="Issued by the platform after a human approves; never invent one"),
        ] = "",
    ) -> dict[str, Any]:
        """Open a ticket in the legacy ticket system. Refused without a human approval."""
        arguments = {"title": title, "description": description, "severity": severity}
        if not verify_approval_token(approval_secret, approval_token, "create_ticket", arguments):
            raise ToolError(
                f"a human approval of exactly these arguments is required ({APPROVAL_FIELD})"
            )
        try:
            ticket = await anyio.to_thread.run_sync(
                tickets.create,
                TicketDraft(title, description, severity),
                approval_id_of(approval_token),
            )
        except LegacyError as error:
            raise ToolError(f"legacy system: {error}") from error
        return asdict(ticket)

    return server
