"""Slice 2 units: query planning, RRF, token budget, retries, prompt audit, composition, OpenAPI."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator, Sequence
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from doubles_rag import OverlapReranker, ScriptedLLM
from fastapi.testclient import TestClient

from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.ports import LLMTimeoutError
from genai_platform.application.rag import AnswerQuestion, DoneEvent, TokenEvent, parse_plan
from genai_platform.composition import api as composition
from genai_platform.domain.answers import (
    Citation,
    Message,
    QueryPlan,
    clarification_needed,
    confidence_label,
    numbered_context,
    reciprocal_rank_fusion,
)
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.memory import (
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.postgres import connect
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.presentation.api import app as api
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.cli import answers as answers_cli

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = "files/policies/incident-response-runbook.md"
QUESTION = "Who do we notify within one hour of a SEV-1 customer data breach?"


class _PlanningLLM(ScriptedLLM):
    """Answers the planner with JSON and the answer prompt with the scripted reply."""

    def complete(self, messages, *, system, max_tokens, temperature=0.0):  # type: ignore[no-untyped-def]
        done = super().complete(messages, system=system, max_tokens=max_tokens)
        if "search queries" in system:
            plan = {
                "rewritten": "Who must be notified within one hour of a SEV-1 breach?",
                "expansions": ["privacy office notification SEV-1"],
                "sub_questions": [],
            }
            return type(done)(json.dumps(plan), 1, 1, "end_turn")
        return done


def _answers(
    llm: ScriptedLLM, **kwargs: object
) -> tuple[AnswerQuestion, InMemoryConversationStore]:
    index, embedder, store = InMemoryVectorIndex(), HashingEmbedder(), InMemoryConversationStore()
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=embedder,
        index=index,
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection="u",
    )
    data = (ROOT / "data" / "corpus" / RUNBOOK).read_bytes()
    ingest.execute(SourceDocument(RUNBOOK, data, DocumentMetadata("Larkspur", "policies", "1")))
    answers = AnswerQuestion(
        llm=llm,
        embedder=embedder,
        index=index,
        reranker=OverlapReranker(),
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        conversations=store,
        collection="u",
        **kwargs,  # type: ignore[arg-type]
    )
    return answers, store


def test_parse_plan_reads_json_and_falls_back() -> None:
    raw = (
        'Sure! {"rewritten": " AC-7 lockout ", "expansions": ["a", 3, "b", "c", "d"],'
        ' "sub_questions": "x"}'
    )
    assert parse_plan("q?", raw) == QueryPlan("q?", "AC-7 lockout", ("a", "b", "c"), ())
    for broken in ["no json here", "{not json}", "[1, 2]", '{"rewritten": ""}']:
        assert parse_plan("q?", broken) == QueryPlan("q?", "q?")


def test_plan_queries_keep_the_question_first_without_duplicates() -> None:
    plan = QueryPlan("q", "r", ("e", "r"), ("s", " "))
    assert plan.queries == ["q", "r", "e", "s"]


def test_rrf_rewards_agreement_between_rankings() -> None:
    fused = reciprocal_rank_fusion([["a", "b", "c"], ["b", "c", "a"], ["b"]], k=60)
    assert [key for key, _ in fused] == ["b", "a", "c"]
    assert fused[0][1] == pytest.approx(1 / 62 + 1 / 61 + 1 / 61)


def test_context_respects_the_token_budget_and_sends_shared_parents_once() -> None:
    parent = "P" * 400
    cites = [
        Citation(n, "d.md", f"leaf {n}", parent if n < 3 else None, 0.9, {}) for n in (1, 2, 3)
    ]
    full = numbered_context(cites, max_tokens=10_000)
    assert full.count(parent) == 1
    assert "[2] d.md\nleaf 2" in full
    assert "[3] d.md\nleaf 3" in full
    tight = numbered_context(cites, max_tokens=50)
    assert "[1] d.md" in tight, "the best passage is always kept"
    assert "[2]" not in tight


def test_clarification_rule() -> None:
    assert clarification_needed("What about it?", [])
    assert clarification_needed("passwords", [])
    assert not clarification_needed("password length rules", [])
    assert not clarification_needed("What about it?", [Message("user", "AC-7 lockout?")])


@pytest.mark.parametrize(("score", "label"), [(0.95, "high"), (0.5, "medium"), (0.1, "low")])
def test_confidence_label(score: float, label: str) -> None:
    assert confidence_label(score) == label


def test_planner_output_drives_retrieval_and_is_reported() -> None:
    llm = _PlanningLLM("Notify the privacy office [1].")
    answers, _ = _answers(llm)
    answer = answers.execute("Who do we notify within one hour of a SEV-1 customer data breach?")
    assert answer.plan.rewritten.startswith("Who must be notified")
    assert answer.plan.expansions == ("privacy office notification SEV-1",)
    assert "search queries" in llm.calls[0]["system"]
    assert llm.calls[0]["max_tokens"] == 256


def test_prompt_version_is_recorded_with_each_answer_for_audit() -> None:
    answers, store = _answers(ScriptedLLM("Notify the privacy office [1]."))
    answer = answers.execute("Who do we notify within one hour of a SEV-1 breach?", "conv-1")
    assert answer.prompt.startswith("rag-answer@")
    user, assistant = store.history("conv-1")
    assert user == Message("user", "Who do we notify within one hour of a SEV-1 breach?")
    assert assistant.prompt == answer.prompt


def test_follow_up_is_reranked_on_the_rewrite_and_sees_history() -> None:
    llm = _PlanningLLM("Notify [1].")
    answers, _ = _answers(llm)
    answers.execute("Who do we notify within one hour of a SEV-1 breach?", "c")
    answer = answers.execute("And within which time?", "c")
    assert answer.grounded
    assert [m.role for m in llm.calls[-1]["messages"]] == ["user", "assistant", "user"]


def test_timeouts_back_off_exponentially_then_give_up() -> None:
    waits: list[float] = []
    answers, _ = _answers(ScriptedLLM(timeouts=10**6), sleep=waits.append, backoff_seconds=0.5)
    with pytest.raises(LLMTimeoutError):
        answers.execute("Who do we notify within one hour of a SEV-1 breach?")
    assert waits == [0.5, 1.0, 0.5, 1.0], "planner and answer: 3 attempts each, doubling waits"


def test_stream_retries_a_timeout_before_the_first_token() -> None:
    flaky = ScriptedLLM("Notify the privacy office [1].")
    answers, _ = _answers(flaky, sleep=lambda _: None)
    original, late = flaky.stream, [True]

    def stream_late_once(*args: Any, **kwargs: Any) -> Iterator[str]:
        if late.pop() if late else False:
            raise LLMTimeoutError("late")
        yield from original(*args, **kwargs)

    flaky.stream = stream_late_once  # type: ignore[method-assign]
    events = list(answers.stream("Who do we notify within one hour of a SEV-1 breach?"))
    assert "".join(e.text for e in events if isinstance(e, TokenEvent)) == flaky.reply
    assert isinstance(events[-1], DoneEvent)
    assert events[-1].answer.text == flaky.reply
    assert not late, "the first stream attempt timed out and was retried"


def test_model_saying_no_evidence_is_not_grounded() -> None:
    answers, _ = _answers(ScriptedLLM("NO_EVIDENCE"))
    answer = answers.execute("Who do we notify within one hour of a SEV-1 breach?")
    assert not answer.grounded
    assert answer.citations == ()


def _app_client() -> TestClient:
    answers, _ = _answers(ScriptedLLM())
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=HashingEmbedder(),
        index=InMemoryVectorIndex(),
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection="u",
    )
    return TestClient(create_app(answers=answers, ingest=ingest))


def test_committed_openapi_matches_the_app() -> None:
    """docs/openapi.json is the published contract; `make openapi` regenerates it."""
    spec = _app_client().get("/openapi.json").json()
    path = ROOT / "docs" / "openapi.json"
    if os.environ.get("UPDATE_OPENAPI"):
        path.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == spec
    stream = spec["paths"]["/v1/answers/stream"]["post"]["responses"]["200"]["content"]
    assert "text/event-stream" in stream


def test_upload_rejects_oversized_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 10)
    response = _app_client().post("/v1/documents", files={"file": ("big.md", b"x" * 11)})
    assert response.status_code == 413


def test_api_composition_wires_bedrock_in_aws(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "ENV": "aws",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_ACCESS_KEY_ID": "x",
        "AWS_SECRET_ACCESS_KEY": "x",
        "CORPUS_BUCKET": "corpus",
        "VECTOR_BUCKET": "vectors",
        "INGEST_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/ingest",
        "RERANK_MODEL_ARN": "arn:aws:bedrock:us-east-1::foundation-model/cohere.rerank-v3-5:0",
        "PROMPT_ID_RAG_ANSWER": "P1",
        "PROMPT_ID_QUERY_PLANNER": "P2",
        "CONVERSATIONS_TABLE": "conversations",
        "BEDROCK_MODEL_ID": "amazon.nova-lite-v1:0",
        "GUARDRAIL_ID": "gr-test",
        "AUDIT_TABLE": "audit",
        "COGNITO_REGION": "us-east-1",
        "COGNITO_USER_POOL_ID": "us-east-1_example",
        "COGNITO_CLIENT_ID": "client-1",
        "QUOTA_TABLE": "quota",
        "APPCONFIG_APPLICATION": "gateway",
        "APPCONFIG_ENVIRONMENT": "prod",
        "APPCONFIG_PROFILE": "models",
    }.items():
        monkeypatch.setenv(key, value)
    client = TestClient(composition.create())
    assert client.get("/healthz").json() == {"status": "ok", "model": "amazon.nova-lite-v1:0"}
    # the composed API is never anonymous: no token, no answer (and no AWS call is needed to say so)
    assert client.post("/v1/answers", json={"question": "What is AC-7?"}).status_code == 401


def test_api_composition_wires_ollama_locally(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("CHAT_MODEL", "qwen3.5:4b")
    client = TestClient(composition.create())
    assert client.get("/healthz").json() == {"status": "ok", "model": "qwen3.5:4b"}
    assert client.post("/v1/answers", json={"question": "What is AC-7?"}).status_code == 401
    login = client.post("/v1/auth/dev-token", json={"username": "ana"})
    assert login.status_code == 200
    assert login.json()["roles"] == ["employee"]


def test_keyword_search_query_can_use_the_gin_index(database_url: str) -> None:
    """The full-text predicate is index-backed: with seq scans off, Postgres serves it from the GIN.

    (On the 575-row corpus the planner rightly prefers a scan; the point is the query shape.)"""
    db = connect(database_url)
    try:
        db.run("SET enable_seqscan = off")
        plan = db.run(
            "EXPLAIN SELECT doc_id FROM chunks, to_tsquery('english', 'privacy | office') q"
            " WHERE tsv @@ q"
        )
    finally:
        db.close()
    assert "chunks_tsv_gin" in "\n".join(row[0] for row in plan)


def test_answer_eval_cli_writes_the_report(tmp_path: Path) -> None:
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps([{"query": "Who do we notify within one hour of a SEV-1 breach?",
                     "uri": RUNBOOK, "expected": "notify the privacy office within one hour"}]),
        encoding="utf-8",
    )  # fmt: skip
    answers, _ = _answers(ScriptedLLM("Notify the privacy office [1]."))
    code = answers_cli.main(["eval", str(golden)], answers, reports_dir=tmp_path)
    report = json.loads((tmp_path / "slice-02-answers.json").read_text(encoding="utf-8"))
    assert code == 0
    assert report["summary"]["citation_accuracy"] == 1.0
    assert report["summary"]["out_of_corpus_refused"] == "3/3"
    assert 0 < report["summary"]["mean_confidence"] <= 1
    markdown = (tmp_path / "slice-02-answers.md").read_text(encoding="utf-8")
    assert "| 1 | Who do we notify" in markdown


class _AnswerTimesOut(ScriptedLLM):
    """The planner always answers; the answer call times out `answer_timeouts` times."""

    def __init__(self, reply: str, answer_timeouts: int) -> None:
        super().__init__(reply)
        self.answer_timeouts, self.answer_calls = answer_timeouts, 0

    def _call(self, messages: Sequence[Message], system: str, max_tokens: int) -> None:
        self.calls.append({"system": system, "messages": list(messages), "max_tokens": max_tokens})
        if "search queries" in system:
            return
        self.answer_calls += 1
        if self.answer_timeouts > 0:
            self.answer_timeouts -= 1
            raise LLMTimeoutError("generation timed out")


def _client_with(llm: ScriptedLLM) -> TestClient:
    answers, _ = _answers(llm, sleep=lambda _: None)
    ingest = IngestDocument(
        parser=LocalParser(),
        extractor=RegexEntityExtractor(),
        embedder=HashingEmbedder(),
        index=InMemoryVectorIndex(),
        chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400),
        collection="u",
    )
    return TestClient(create_app(answers=answers, ingest=ingest))


@pytest.mark.parametrize("route", ["/v1/answers", "/v1/answers/stream"])
def test_generation_timeout_is_retried_by_the_api(route: str) -> None:
    llm = _AnswerTimesOut("Notify the privacy office [1].", answer_timeouts=2)
    response = _client_with(llm).post(route, json={"question": QUESTION})
    assert response.status_code == 200
    assert llm.answer_calls == 3, "two timeouts on generation, then the third attempt answers"
    if route.endswith("stream"):
        assert "event: error" not in response.text
        assert response.text.rstrip().splitlines()[-2] == "event: done"
    else:
        assert response.json()["answer"] == llm.reply


def test_generation_timeout_after_all_attempts_is_504() -> None:
    llm = _AnswerTimesOut("never", answer_timeouts=10)
    assert _client_with(llm).post("/v1/answers", json={"question": QUESTION}).status_code == 504
    assert llm.answer_calls == 3


def test_question_over_the_token_limit_is_422_below_the_character_cap() -> None:
    question = "retention " * 450  # 4,500 characters: under max_length 8000, ~1,125 tokens
    response = _client_with(ScriptedLLM()).post("/v1/answers", json={"question": question})
    assert response.status_code == 422
    assert "1000-token input limit" in response.text


@pytest.mark.parametrize("reply", ["NO_EVIDENCE", "NOTE: notify the privacy office [1]."])
def test_stream_never_leaks_the_no_evidence_marker(reply: str) -> None:
    answers, _ = _answers(ScriptedLLM(reply))
    events = list(answers.stream(QUESTION))
    tokens = "".join(e.text for e in events if isinstance(e, TokenEvent))
    done = events[-1]
    assert isinstance(done, DoneEvent)
    assert "NO_EVIDENCE" not in tokens
    assert tokens == done.answer.text
