"""Slice 5a review: a compliance review acts with the roles of whoever asked. The agents reach the
documents and the compliance database through the MCP servers, and those servers decide by role,
so a caller can never get more through /v1/reviews than through the answers API."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

from doubles_agents import ROOT, Call, FakeRows, RoutedLLM, Say, ScriptedModel, engine, serve, stack
from doubles_agents import models as scripted_models
from doubles_gateway import AUDIENCE, SECRET, FakeClock
from fastapi.testclient import TestClient
from test_gateway_auth_routes import _plain_parts

from genai_platform.application.governance import AnswerWithSql
from genai_platform.application.reviews import ReviewService
from genai_platform.domain.agents import AccessPolicy
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.mcp import asgi
from genai_platform.presentation.mcp.enterprise_tools import create_enterprise_tools

POLICY = AccessPolicy(
    {"employee": frozenset({"identity"}), "compliance-analyst": frozenset({"identity", "records-management", "security-controls"})},
    {"retention_schedule": "records-management", "security_controls": "security-controls"},
)  # fmt: skip
SQL = "SELECT identifier FROM security_controls WHERE identifier = 'AC-7'"


def researcher() -> ScriptedModel:
    return ScriptedModel([
        Call("search_documents", {"query": "payroll records retained and destroyed"}),
        Call("query_compliance_db", {"question": "What is control AC-7?"}),
        Say("done"),
    ])  # fmt: skip


def run_review(role_claims: list[str]) -> Any:
    """One review through the API as a token with these roles; returns (status code, trail by tool)."""
    rows, audit = FakeRows(), InMemoryAuditLog()
    llm = RoutedLLM({"postgresql select": '{"sql": "' + SQL + '"}'})
    sql = AnswerWithSql(llm=llm, prompts=YamlPromptRegistry(ROOT / "prompts"), executor=rows, guardrails=engine(),
                        audit=audit, allowed_tables=["retention_schedule", "security_controls"], access=POLICY)  # fmt: skip
    tools = create_enterprise_tools(sql=sql, tickets=SimpleNamespace(), approval_secret=SECRET)
    with stack() as s, serve(asgi(tools)) as tools_base:
        scripted = scripted_models(approve_flow=False)
        scripted["researcher"] = researcher()
        runtime = s.runtime(
            scripted,
            tools_url=tools_base + "/mcp",
            role="service-wide-analyst-that-must-not-be-used",
        )
        service = ReviewService(runtime=runtime, audit=audit)
        clock = FakeClock()
        identity = LocalJwtIdentity(SECRET, audience=AUDIENCE, clock=clock.now)
        answers, ingest = _plain_parts()
        client = TestClient(
            create_app(
                answers=answers, ingest=ingest, audit=audit, reviews=service, identity=identity
            )
        )
        headers = {"Authorization": f"Bearer {identity.issue('u', role_claims, ttl_seconds=60)}"}
        started = client.post(
            "/v1/reviews", json={"question": "Does the standard meet AC-7?"}, headers=headers
        )
        if started.status_code != 202:
            return started.status_code, {}, audit, rows
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            review = client.get(f"/v1/reviews/{started.json()['id']}", headers=headers).json()
            if review["status"] not in {"running"}:
                break
            time.sleep(0.1)
        return (
            202,
            {t["tool"]: t for t in review["trail"] if t["agent"] == "researcher"},
            audit,
            rows,
        )


def test_a_compliance_analyst_review_reads_the_restricted_documents_and_tables() -> None:
    code, trail, _, rows = run_review(["compliance-analyst"])
    assert code == 202
    assert "payroll-retention.md" in trail["search_documents"]["output"]
    assert trail["query_compliance_db"]["status"] == "ok"
    assert rows.statements == [SQL]


def test_an_employee_review_reads_neither_the_restricted_documents_nor_the_tables() -> None:
    code, trail, _, rows = run_review(["employee"])
    assert code == 202
    assert "payroll-retention.md" not in trail["search_documents"]["output"]
    assert trail["query_compliance_db"]["status"] == "error"
    assert "not permitted" in trail["query_compliance_db"]["output"]
    assert rows.statements == [], "the statement never reached the database"


def test_a_caller_without_a_role_cannot_start_a_review_and_the_refusal_is_audited() -> None:
    code, _, audit, rows = run_review([])
    assert code == 403
    assert [e.kind for e in audit.find("u")] == ["access_denied"]
    assert rows.statements == []


def test_the_roles_of_the_caller_are_the_ones_the_agents_send_not_the_service_role() -> None:
    """The runtime was built with a service-wide role that no policy knows: if it were used, the
    analyst scenario above could not have read anything."""
    _, trail, _, _ = run_review(["compliance-analyst", "employee"])
    assert "payroll-retention.md" in trail["search_documents"]["output"]
    assert trail["query_compliance_db"]["status"] == "ok", (
        "a comma list of roles reaches the tools server"
    )
