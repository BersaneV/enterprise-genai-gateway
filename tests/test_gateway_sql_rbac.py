"""Slice 5a (closes a slice 4 pending item): `query_compliance_db` and /v1/sql-answers apply the caller's
role. A statement that touches a table the role may not read is refused before it reaches the database,
and the refusal is audited."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from doubles_agents import ROOT, FakeRows, RoutedLLM, engine, serve, stack
from doubles_agents import models as scripted_models
from doubles_gateway import SECRET, FakeClock
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from starlette.types import ASGIApp, Receive, Scope, Send

from genai_platform.application.governance import AnswerWithSql
from genai_platform.application.ports import AccessDeniedError
from genai_platform.domain.agents import AccessPolicy, Limits, ReviewTask
from genai_platform.infrastructure.local.access import load_access
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.strands_runtime import _stop
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.mcp import asgi
from genai_platform.presentation.mcp.enterprise_tools import create_enterprise_tools

POLICY = AccessPolicy(
    {
        "employee": frozenset({"identity"}),
        "analyst": frozenset({"records-management", "security-controls"}),
        "records": frozenset({"records-management"}),
    },
    {"retention_schedule": "records-management", "security_controls": "security-controls"},
)
CONTROLS = "SELECT identifier FROM security_controls WHERE identifier = 'AC-7'"
JOIN = "SELECT r.id FROM retention_schedule r JOIN security_controls s ON true"
UNMAPPED = "SELECT * FROM audit_events"


def build(
    sql: str, *, access: AccessPolicy | None = POLICY
) -> tuple[AnswerWithSql, FakeRows, InMemoryAuditLog]:
    rows, audit = FakeRows(), InMemoryAuditLog()
    llm = RoutedLLM({"postgresql select": '{"sql": "' + sql + '"}'})
    answers = AnswerWithSql(
        llm=llm,
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        executor=rows,
        guardrails=engine(),
        audit=audit,
        allowed_tables=["retention_schedule", "security_controls", "audit_events"],
        access=access,
    )
    return answers, rows, audit


def test_a_role_that_may_not_read_a_table_is_refused_before_the_database_and_audited() -> None:
    answers, rows, audit = build(CONTROLS)
    with pytest.raises(AccessDeniedError, match="security_controls") as caught:
        answers.execute("What is AC-7?", roles={"employee"}, subject="ana")
    assert (caught.value.kind, caught.value.resource) == ("table", "security_controls")
    assert rows.statements == [], "the statement never reached the database"
    (event,) = [e for e in audit.find("ana") if e.kind == "access_denied"]
    assert event.detail["resource"] == "security_controls" and event.detail["roles"] == ["employee"]


def test_a_role_that_may_read_the_table_gets_the_rows() -> None:
    answers, rows, _ = build(CONTROLS)
    assert answers.execute("What is AC-7?", roles={"analyst"}, subject="lea").rows == [
        ["AC-7", "Unsuccessful Logon Attempts"]
    ]
    assert rows.statements == [CONTROLS]


def test_one_forbidden_table_in_a_join_refuses_the_whole_statement() -> None:
    answers, rows, _ = build(JOIN)
    with pytest.raises(AccessDeniedError, match="security_controls"):
        answers.execute("both", roles={"records"})
    assert rows.statements == []


def test_a_table_the_policy_does_not_map_to_a_domain_is_refused_for_everyone() -> None:
    answers, rows, _ = build(UNMAPPED)
    with pytest.raises(AccessDeniedError, match="audit_events"):
        answers.execute("anything", roles={"analyst"})
    assert rows.statements == []


def test_no_roles_means_no_rbac_for_callers_that_predate_authentication() -> None:
    answers, rows, _ = build(CONTROLS)
    answers.execute("What is AC-7?")
    answers_without_policy, rows2, _ = build(CONTROLS, access=None)
    answers_without_policy.execute("What is AC-7?", roles={"employee"})
    assert len(rows.statements) == 1 and len(rows2.statements) == 1


def test_the_shipped_policy_maps_every_allowlisted_table() -> None:
    policy = load_access(ROOT / "policies" / "access.yaml")
    assert policy.allows_table({"compliance-analyst"}, "retention_schedule")
    assert policy.allows_table({"compliance-analyst"}, "SECURITY_CONTROLS")
    assert not policy.allows_table({"employee"}, "security_controls")
    assert not policy.allows_table({"compliance-analyst"}, "pg_authid")


def test_the_http_route_answers_403_for_a_role_that_may_not_read_the_table() -> None:
    answers, _, _ = build(CONTROLS)
    clock = FakeClock()
    identity = LocalJwtIdentity(SECRET, audience="a", clock=clock.now)
    app = create_app(
        answers=SimpleNamespace(model="stub"),  # type: ignore[arg-type]
        ingest=SimpleNamespace(),  # type: ignore[arg-type]
        sql=answers,
        identity=identity,
    )
    client = TestClient(app)

    def ask(role: str) -> Any:
        token = identity.issue("u", [role], ttl_seconds=60)
        return client.post(
            "/v1/sql-answers",
            json={"question": "What is AC-7?"},
            headers={"Authorization": f"Bearer {token}"},
        )

    denied = ask("employee")
    assert denied.status_code == 403 and "security_controls" in denied.json()["detail"]
    assert ask("analyst").status_code == 200


def test_the_mcp_tool_applies_the_role_header_and_defaults_to_the_least_privileged_role(
    tmp_path: Path,
) -> None:
    answers, rows, _ = build(CONTROLS)
    tools = create_enterprise_tools(sql=answers, tickets=SimpleNamespace(), approval_secret=SECRET)

    def call(url: str, role: str | None) -> Any:
        async def run() -> Any:
            http: Any = httpx.AsyncClient(headers={"x-gateway-role": role} if role else {})
            async with Client(streamable_http_client(url, http_client=http)) as client:
                return await client.call_tool("query_compliance_db", {"question": "What is AC-7?"})

        return asyncio.run(run())

    with serve(asgi(tools)) as base:
        url = base + "/mcp"
        for role in ("employee", None):
            refused = call(url, role)
            assert refused.is_error and "not permitted" in refused.content[0].text
        assert rows.statements == []
        allowed = call(url, "analyst")
        assert not allowed.is_error and allowed.structured_content["sql"] == CONTROLS


def test_the_agent_runtime_sends_its_role_to_both_mcp_servers(tmp_path: Path) -> None:
    """Without the header the tools server would treat the agents as the least privileged role and
    `query_compliance_db` would refuse every question of the compliance review."""
    seen: list[str | None] = []

    class Spy:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] == "http":
                headers = {k.decode(): v.decode() for k, v in scope["headers"]}
                seen.append(headers.get("x-gateway-role"))
            await self.app(scope, receive, send)

    answers, _, _ = build(CONTROLS)
    tools = create_enterprise_tools(sql=answers, tickets=SimpleNamespace(), approval_secret=SECRET)
    with stack() as s, serve(Spy(asgi(tools))) as base:
        runtime = s.runtime(scripted_models(), tools_url=base + "/mcp")
        run = runtime._build(ReviewTask("r1", "s1", "q", Limits()))
        _stop(run.clients)
    assert seen, "the tools server was never contacted"
    assert set(seen) == {"compliance-analyst"}
