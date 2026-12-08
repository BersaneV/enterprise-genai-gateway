"""Oracle (3) API: synchronous, asynchronous (job + status) and SSE answers, request validation (422),
token limits, timeout retries, conversation history, clarification, upload with status and OpenAPI.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from doubles_rag import OverlapReranker, ScriptedLLM
from fastapi.testclient import TestClient

from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.answers import NO_EVIDENCE
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.memory import (
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.presentation.api.app import create_app

ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = "files/policies/incident-response-runbook.md"
QUESTION = "Who do we notify within one hour of a SEV-1 customer data breach?"
EXPECTED = "notify the privacy office within one hour"


def _client(llm: ScriptedLLM) -> TestClient:
    index, embedder = InMemoryVectorIndex(), HashingEmbedder()
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection="api",
    )
    data = (ROOT / "data" / "corpus" / RUNBOOK).read_bytes()
    ingest.execute(SourceDocument(RUNBOOK, data, DocumentMetadata("Larkspur", "policies", "1")))
    answers = AnswerQuestion(
        llm=llm,
        embedder=embedder,
        index=index,
        reranker=OverlapReranker(),
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        conversations=InMemoryConversationStore(),
        collection="api",
        sleep=lambda _: None,
    )
    return TestClient(create_app(answers=answers, ingest=ingest))


def _poll(client: TestClient, url: str, done: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        body: dict[str, Any] = client.get(url).json()
        if done(body):
            return body
        time.sleep(0.05)
    raise AssertionError(f"{url} did not finish: {body}")


def _events(client: TestClient, payload: dict[str, Any]) -> list[tuple[str, Any]]:
    with client.stream("POST", "/v1/answers/stream", json=payload) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        events, name = [], "message"
        for line in response.iter_lines():
            if line.startswith("event:"):
                name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                events.append((name, json.loads(line.removeprefix("data:").strip())))
                name = "message"
    return events


def test_sync_answer_cites_the_retrieved_passage() -> None:
    response = _client(ScriptedLLM("Page the commander and notify the privacy office [1].")).post(
        "/v1/answers", json={"question": QUESTION}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["answer"] == "Page the commander and notify the privacy office [1]."
    assert body["grounded"] is True and body["clarification"] is False
    assert 0 < body["confidence"] <= 1 and body["confidence_label"] in {"low", "medium", "high"}
    assert body["conversation_id"]
    assert body["prompt"].startswith("rag-answer@")
    assert body["plan"]["original"] == QUESTION
    assert any(c["doc_id"] == RUNBOOK and EXPECTED in c["text"] for c in body["citations"])
    assert body["citations"][0]["number"] == 1 and body["citations"][0]["cited"] is True


INVALID = [
    {},
    {"question": ""},
    {"question": "   "},
    {"question": "What is AC-7?", "max_tokens": 0},
    {"question": "What is AC-7?", "max_tokens": 100_000},
    {"question": "word " * 5000},
    {"question": "What is AC-7?", "conversation_id": "not a valid id!"},
    {"question": "What is AC-7?", "unexpected": True},
]


@pytest.mark.parametrize("path", ["/v1/answers", "/v1/answers/stream", "/v1/answer-jobs"])
@pytest.mark.parametrize("payload", INVALID, ids=range(len(INVALID)))
def test_invalid_request_is_422(path: str, payload: dict[str, Any]) -> None:
    llm = ScriptedLLM()
    assert _client(llm).post(path, json=payload).status_code == 422
    assert llm.calls == [], "an invalid request never reaches the model"


def test_max_tokens_reaches_the_model() -> None:
    llm = ScriptedLLM()
    assert _client(llm).post("/v1/answers", json={"question": QUESTION, "max_tokens": 48}).status_code == 200
    assert llm.calls[-1]["max_tokens"] == 48


def test_async_job_runs_and_reports_status() -> None:
    client = _client(ScriptedLLM())
    created = client.post("/v1/answer-jobs", json={"question": QUESTION})
    assert created.status_code == 202
    job = created.json()
    assert job["status"] in {"queued", "running", "succeeded"}
    done = _poll(client, f"/v1/answer-jobs/{job['id']}", lambda b: b["status"] in {"succeeded", "failed"})
    assert done["status"] == "succeeded"
    assert any(c["doc_id"] == RUNBOOK and EXPECTED in c["text"] for c in done["result"]["citations"])
    assert client.get("/v1/answer-jobs/does-not-exist").status_code == 404


def test_sse_streams_plan_sources_tokens_then_done() -> None:
    events = _events(_client(ScriptedLLM("Notify the privacy office within one hour [1].")), {"question": QUESTION})
    names = [n for n, _ in events]
    assert names[0] == "plan" and names[1] == "sources" and names[-1] == "done"
    assert set(names[2:-1]) == {"token"}
    done = events[-1][1]
    assert "".join(d["text"] for n, d in events if n == "token") == done["answer"]
    assert done["citations"] == events[1][1]["citations"]
    assert any(c["doc_id"] == RUNBOOK and EXPECTED in c["text"] for c in done["citations"])


def test_timeout_is_retried() -> None:
    llm = ScriptedLLM(timeouts=1)
    response = _client(llm).post("/v1/answers", json={"question": QUESTION})
    assert response.status_code == 200
    assert llm.timeouts == 0 and len(llm.calls) >= 2


def test_persistent_timeout_is_504_and_an_sse_error_event() -> None:
    assert _client(ScriptedLLM(timeouts=10**6)).post("/v1/answers", json={"question": QUESTION}).status_code == 504
    events = _events(_client(ScriptedLLM(timeouts=10**6)), {"question": QUESTION})
    assert events[-1][0] == "error"


def test_model_failure_is_502() -> None:
    assert _client(ScriptedLLM(error=True)).post("/v1/answers", json={"question": QUESTION}).status_code == 502


def test_question_outside_the_corpus_has_no_evidence() -> None:
    body = _client(ScriptedLLM()).post("/v1/answers", json={"question": "Who painted the Mona Lisa?"}).json()
    assert body["grounded"] is False
    assert body["answer"] == NO_EVIDENCE
    assert body["citations"] == []


def test_conversation_history_reaches_the_model() -> None:
    llm = ScriptedLLM()
    client = _client(llm)
    first = client.post("/v1/answers", json={"question": QUESTION}).json()
    follow = client.post(
        "/v1/answers", json={"question": "And who approves the customer letters?", "conversation_id": first["conversation_id"]}
    )
    assert follow.status_code == 200 and follow.json()["conversation_id"] == first["conversation_id"]
    assert any(m.content == QUESTION for m in llm.calls[-1]["messages"])


def test_ambiguous_question_gets_a_clarifying_question() -> None:
    llm = ScriptedLLM()
    body = _client(llm).post("/v1/answers", json={"question": "What about it?"}).json()
    assert body["clarification"] is True
    assert body["answer"].endswith("?") and body["citations"] == []
    assert llm.calls == []


def test_upload_reports_status_and_becomes_citable() -> None:
    client = _client(ScriptedLLM())
    text = b"# Travel policy\n\nEmployees must book flights through the travel desk at least 14 days ahead."
    created = client.post("/v1/documents", files={"file": ("travel.md", text, "text/markdown")})
    assert created.status_code == 202
    doc = created.json()
    assert doc["status"] in {"queued", "processing", "indexed"} and doc["filename"] == "travel.md"
    done = _poll(client, f"/v1/documents/{doc['id']}", lambda b: b["status"] in {"indexed", "failed"})
    assert done["status"] == "indexed" and done["chunks"] >= 1
    body = client.post("/v1/answers", json={"question": "How early must employees book flights through the travel desk?"}).json()
    assert any(c["doc_id"] == "uploads/travel.md" and "14 days ahead" in c["text"] for c in body["citations"])
    assert client.get("/v1/documents/does-not-exist").status_code == 404


@pytest.mark.parametrize(
    ("name", "data", "status"),
    [("tool.exe", b"MZ\x90\x00", 415), ("empty.md", b"", 422)],
)
def test_upload_rejects_unsupported_or_empty_files(name: str, data: bytes, status: int) -> None:
    assert _client(ScriptedLLM()).post("/v1/documents", files={"file": (name, data)}).status_code == status


def test_openapi_documents_every_route() -> None:
    paths = _client(ScriptedLLM()).get("/openapi.json").json()["paths"]
    for path in ["/v1/answers", "/v1/answers/stream", "/v1/answer-jobs", "/v1/answer-jobs/{job_id}",
                 "/v1/documents", "/v1/documents/{document_id}"]:  # fmt: skip
        assert path in paths
