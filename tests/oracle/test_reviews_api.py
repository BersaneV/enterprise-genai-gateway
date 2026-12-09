"""Oracle (slice 4): the HTTP surface of the compliance review: start a review, list pending approvals, approve or
deny, read the tool trail, receive signed legacy webhooks; and the full journey API -> agents -> MCP -> legacy."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from doubles_agents import EXPECTED, SECRET, TICKET, FakeRuntime, ScriptedModel, Say, Stack, models, stack
from fastapi.testclient import TestClient

from genai_platform.application.reviews import ReviewService
from genai_platform.domain.agents import webhook_signature
from genai_platform.infrastructure.local.events import InMemoryEventPublisher
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.presentation.api.app import create_app

HOOK = b"hook-secret"


def _client(runtime: Any, *, reviews: bool = True) -> tuple[TestClient, ReviewService | None, InMemoryEventPublisher]:
    audit, events = InMemoryAuditLog(), InMemoryEventPublisher()
    service = ReviewService(runtime=runtime, audit=audit) if reviews else None
    app = create_app(answers=SimpleNamespace(model="stub"), ingest=SimpleNamespace(), audit=audit, reviews=service, events=events, webhook_secret=HOOK)  # type: ignore[arg-type]
    return TestClient(app), service, events


def _wait(client: TestClient, review_id: str, *statuses: str) -> dict[str, Any]:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        body = client.get(f"/v1/reviews/{review_id}").json()
        if body["status"] in statuses:
            return body  # type: ignore[no-any-return]
        time.sleep(0.05)
    raise AssertionError(f"review stayed {body['status']}")


def test_start_list_approve_and_read_the_trail() -> None:
    client, _, _ = _client(FakeRuntime())
    started = client.post("/v1/reviews", json={"question": "Does the password standard meet AC-7?"})
    assert started.status_code == 202 and started.json()["status"] in {"running", "awaiting_approval"}
    review = _wait(client, started.json()["id"], "awaiting_approval")
    assert [t["tool"] for t in review["trail"]] == ["search_documents"]
    (pending,) = client.get("/v1/approvals").json()
    assert pending["tool"] == "create_ticket" and pending["review_id"] == review["id"] and pending["arguments"] == {"title": "T"} and pending["status"] == "pending"
    decided = client.post(f"/v1/approvals/{pending['id']}/decision", json={"decision": "approve", "decided_by": "ana"})
    assert decided.status_code == 202
    done = _wait(client, review["id"], "completed")
    assert done["answer"] == "Ticket T-1 created." and done["approvals"][0]["status"] == "approved" and done["approvals"][0]["decided_by"] == "ana"
    assert client.get("/v1/approvals").json() == []


def test_deny_and_cancel() -> None:
    client, _, _ = _client(FakeRuntime())
    review = _wait(client, client.post("/v1/reviews", json={"question": "q1"}).json()["id"], "awaiting_approval")
    client.post(f"/v1/approvals/{review['approvals'][0]['id']}/decision", json={"decision": "deny", "decided_by": "bob", "note": "not now"})
    denied = _wait(client, review["id"], "denied")
    assert denied["stop_reason"] == "denied" and denied["approvals"][0]["status"] == "denied"
    second = _wait(client, client.post("/v1/reviews", json={"question": "q2"}).json()["id"], "awaiting_approval")
    cancelled = client.post(f"/v1/reviews/{second['id']}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled" and client.get("/v1/approvals").json() == []


def test_errors_are_explicit() -> None:
    client, _, _ = _client(FakeRuntime())
    review = _wait(client, client.post("/v1/reviews", json={"question": "q"}).json()["id"], "awaiting_approval")
    approval_id = review["approvals"][0]["id"]
    assert client.post(f"/v1/approvals/{approval_id}/decision", json={"decision": "approve", "decided_by": "ana"}).status_code == 202
    assert client.post(f"/v1/approvals/{approval_id}/decision", json={"decision": "deny", "decided_by": "bob"}).status_code == 409
    assert client.post("/v1/approvals/nope/decision", json={"decision": "approve", "decided_by": "ana"}).status_code == 404
    assert client.get("/v1/reviews/nope").status_code == 404 and client.post("/v1/reviews/nope/cancel").status_code == 404
    assert client.post("/v1/reviews", json={"question": ""}).status_code == 422
    assert client.post("/v1/reviews", json={"question": "q", "mode": "chaos"}).status_code == 422
    assert client.post("/v1/reviews", json={"question": "q", "limits": {"turns": 0}}).status_code == 422
    assert client.post("/v1/reviews", json={"question": "q", "limits": {"turns": 1000}}).status_code == 422
    assert client.post(f"/v1/approvals/{approval_id}/decision", json={"decision": "maybe", "decided_by": "ana"}).status_code == 422
    unconfigured, _, _ = _client(FakeRuntime(), reviews=False)
    assert unconfigured.post("/v1/reviews", json={"question": "q"}).status_code == 503 and unconfigured.get("/v1/approvals").status_code == 503


def test_a_failed_runtime_is_reported_not_raised() -> None:
    client, _, _ = _client(FakeRuntime(fail=True))
    review = _wait(client, client.post("/v1/reviews", json={"question": "q"}).json()["id"], "failed")
    assert "model server down" in review["error"]


def test_webhooks_need_a_valid_signature() -> None:
    client, _, events = _client(FakeRuntime())
    body = json.dumps({"type": "ticket.updated", "ticket": {"id": "T-1", "status": "closed"}}).encode()
    headers = {"x-legacy-signature": webhook_signature(HOOK, body), "content-type": "application/json"}
    assert client.post("/v1/webhooks/legacy", content=body, headers=headers).status_code == 202
    assert events.events == [("ticket.updated", {"ticket": {"id": "T-1", "status": "closed"}})]
    assert client.post("/v1/webhooks/legacy", content=body, headers={**headers, "x-legacy-signature": "sha256=00"}).status_code == 401
    assert client.post("/v1/webhooks/legacy", content=body).status_code == 401
    bad = b"not json"
    assert client.post("/v1/webhooks/legacy", content=bad, headers={"x-legacy-signature": webhook_signature(HOOK, bad)}).status_code == 400
    assert len(events.events) == 1


# --- the whole journey ------------------------------------------------------------------------------------


@pytest.fixture
def journey() -> Any:
    with stack() as s:
        yield s


def _api(s: Stack, m: dict[str, ScriptedModel]) -> TestClient:
    service = ReviewService(runtime=s.runtime(m), audit=s.audit)
    app = create_app(answers=SimpleNamespace(model="stub"), ingest=SimpleNamespace(), audit=s.audit, reviews=service)  # type: ignore[arg-type]
    return TestClient(app)


def test_journey_compliance_review_creates_the_ticket_only_after_the_yes(journey: Stack) -> None:
    client = _api(journey, models())
    review = _wait(client, client.post("/v1/reviews", json={"question": "Does the password standard meet control AC-7?"}).json()["id"], "awaiting_approval")
    assert [(t["agent"], t["tool"]) for t in review["trail"]] == EXPECTED[:-1] and journey.tickets() == []
    (pending,) = client.get("/v1/approvals").json()
    assert pending["arguments"] == TICKET
    client.post(f"/v1/approvals/{pending['id']}/decision", json={"decision": "approve", "decided_by": "ana"})
    done = _wait(client, review["id"], "completed")
    assert done["answer"] == "Review complete: the ticket was created." and len(journey.tickets()) == 1
    assert [(t["agent"], t["tool"]) for t in done["trail"]] == EXPECTED
    assert {"review_started", "tool_call", "tool_approved", "approval_decided"} <= {e.kind for e in journey.audit.find(review["id"])}


def test_journey_with_a_no_ends_without_a_ticket(journey: Stack) -> None:
    client = _api(journey, models())
    review = _wait(client, client.post("/v1/reviews", json={"question": "Does the password standard meet control AC-7?"}).json()["id"], "awaiting_approval")
    client.post(f"/v1/approvals/{client.get('/v1/approvals').json()[0]['id']}/decision", json={"decision": "deny", "decided_by": "bob"})
    done = _wait(client, review["id"], "denied")
    assert journey.tickets() == [] and done["trail"][-1]["status"] == "denied" and "tool_denied" in {e.kind for e in journey.audit.find(review["id"])}


def test_the_ticket_secret_is_never_part_of_any_response(journey: Stack) -> None:
    client = _api(journey, models())
    review = _wait(client, client.post("/v1/reviews", json={"question": "q"}).json()["id"], "awaiting_approval")
    client.post(f"/v1/approvals/{client.get('/v1/approvals').json()[0]['id']}/decision", json={"decision": "approve", "decided_by": "ana"})
    done = _wait(client, review["id"], "completed")
    assert SECRET.decode() not in json.dumps(done) and "approval_token" not in json.dumps(done["approvals"]) and Say  # noqa: S105
