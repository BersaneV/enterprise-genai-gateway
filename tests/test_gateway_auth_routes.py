"""Slice 5a: every protected route refuses a missing token (the oracle's first test sends a JSON
body with GET, which the HTTP client cannot do, so it is repeated here with the right shapes), the
development login, and the constraints of create_app."""

from __future__ import annotations

import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from doubles_agents import FakeRuntime
from doubles_gateway import AUDIENCE, PASSWORDS, SECRET, FakeClock, gateway_app
from doubles_rag import OverlapReranker, ScriptedLLM
from fastapi.testclient import TestClient

from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.rag import AnswerQuestion
from genai_platform.application.reviews import ReviewService
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import (
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.presentation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
PROTECTED = [
    ("post", "/v1/answers", {"json": {"question": PASSWORDS}}),
    ("post", "/v1/answers/stream", {"json": {"question": PASSWORDS}}),
    ("post", "/v1/answer-jobs", {"json": {"question": PASSWORDS}}),
    ("get", "/v1/answer-jobs/nope", {}),
    ("get", "/v1/approvals", {}),
    ("get", "/v1/reviews/nope", {}),
    ("post", "/v1/sql-answers", {"json": {"question": PASSWORDS}}),
    ("post", "/v1/reviews", {"json": {"question": PASSWORDS}}),
    ("post", "/v1/documents", {"files": {"file": ("a.md", b"# a")}}),
    ("get", "/v1/answers/x/lineage", {}),
]


def _plain_parts() -> tuple[AnswerQuestion, IngestDocument]:
    index, embedder = InMemoryVectorIndex(), HashingEmbedder()
    answers = AnswerQuestion(
        llm=ScriptedLLM(),
        embedder=embedder,
        index=index,
        reranker=OverlapReranker(),
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        conversations=InMemoryConversationStore(),
        collection="t",
    )
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection="t",
    )
    return answers, ingest


@pytest.mark.parametrize(("method", "url", "kwargs"), PROTECTED)
def test_a_protected_route_without_a_token_is_401(
    method: str, url: str, kwargs: dict[str, Any], tmp_path: Path
) -> None:
    response = getattr(gateway_app(tmp_path).client, method)(url, **kwargs)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_the_open_routes_stay_open(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    assert api.client.get("/healthz").status_code == 200
    assert api.client.get("/openapi.json").status_code == 200
    assert (
        api.client.post("/v1/webhooks/legacy", content=b"{}").status_code == 503
    )  # not configured


def test_the_dev_login_exists_only_when_an_issuer_and_users_are_given(tmp_path: Path) -> None:
    assert gateway_app(tmp_path).client.get("/v1/auth/dev-users").status_code == 404  # not mounted
    answers, ingest = _plain_parts()
    identity = LocalJwtIdentity(SECRET, audience=AUDIENCE, clock=FakeClock().now)
    users = {"ana": ["employee"], "visitor": []}
    client = TestClient(
        create_app(
            answers=answers, ingest=ingest, identity=identity, issuer=identity, dev_users=users
        )
    )
    assert client.get("/v1/auth/dev-users").json() == {"ana": ["employee"], "visitor": []}
    login = client.post("/v1/auth/dev-token", json={"username": "ana"}).json()
    assert login["roles"] == ["employee"]
    assert login["token_type"] == "bearer"  # noqa: S105 - the scheme name
    assert identity.authenticate(login["access_token"]).subject == "ana"
    assert client.post("/v1/auth/dev-token", json={"username": "mallory"}).status_code == 404


def test_the_authenticated_subject_replaces_the_typed_names_in_reviews(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    service = ReviewService(runtime=FakeRuntime(), audit=api.audit)
    answers, ingest = _plain_parts()
    app = create_app(
        answers=answers, ingest=ingest, audit=api.audit, reviews=service, identity=api.identity
    )
    client, headers = TestClient(app), api.token("ana")
    started = client.post(
        "/v1/reviews", json={"question": "q", "requester": "mallory"}, headers=headers
    )
    review_id = started.json()["id"]
    deadline = time.monotonic() + 10
    while not service.get(review_id).approvals and time.monotonic() < deadline:
        time.sleep(0.02)
    started_event = next(e for e in api.audit.find(review_id) if e.kind == "review_started")
    assert started_event.detail["requester"] == "ana"
    approval = service.get(review_id).approvals[0].id
    body = {"decision": "approve", "decided_by": "mallory"}
    assert (
        client.post(f"/v1/approvals/{approval}/decision", json=body, headers=headers).status_code
        == 202
    )
    assert service.get(review_id).approvals[0].decided_by == "ana"


def test_a_gateway_without_an_identity_provider_is_refused(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    answers, ingest = _plain_parts()
    with pytest.raises(ValueError, match="identity"):
        create_app(answers=answers, ingest=ingest, gateway=api.gateway)


def test_a_signing_secret_shorter_than_the_hash_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        LocalJwtIdentity(b"short", audience="a")


def test_a_document_refusal_is_the_same_403_on_the_sync_and_the_stream_route(
    tmp_path: Path,
) -> None:
    api = gateway_app(tmp_path)
    payload = {
        "question": "How long are payroll records retained before they are destroyed?",
        "documents": ["files/policies/payroll-retention.md"],
    }
    sync = api.client.post("/v1/answers", json=payload, headers=api.token())
    streamed = api.client.post("/v1/answers/stream", json=payload, headers=api.token())
    assert sync.status_code == streamed.status_code == 403
    assert sync.json() == streamed.json()
    assert "files/policies/payroll-retention.md" in streamed.json()["detail"]
    assert "text/event-stream" not in streamed.headers["content-type"]
    allowed = api.client.post(
        "/v1/answers/stream", json=payload, headers=api.token("lea", ["compliance-analyst"])
    )
    assert allowed.status_code == 200
