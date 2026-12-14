"""Slice 5b rules beyond the oracle: what holds a concurrency slot, what is never cached, what a
broken corpus version does, the composition knobs, retention and the cache demo script."""

import json
import shutil
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from contract.test_answer_cache_contract import entry
from doubles_cache import CacheApi, ScriptedEmbedder, cache_app, wait_until
from doubles_gateway import MODELS, PASSWORDS, ROOT, FakeProvider
from fastapi.testclient import TestClient

from genai_platform.application.caching import AnswerCaching
from genai_platform.application.concurrency import ConcurrencyLimit
from genai_platform.application.ports import ConcurrencyLimitError
from genai_platform.composition import api as composition_api
from genai_platform.composition import gateway as composition_gateway
from genai_platform.composition.governance import audit_log, retention
from genai_platform.domain.answers import Message
from genai_platform.domain.cache import guard_terms
from genai_platform.infrastructure.aws.bedrock import BedrockConverse
from genai_platform.infrastructure.local.answer_cache import InMemoryAnswerCache
from genai_platform.infrastructure.local.embedders import HashingEmbedder, OllamaEmbedder
from genai_platform.infrastructure.local.ollama_chat import OllamaChat
from genai_platform.infrastructure.local.postgres import connect
from genai_platform.infrastructure.local.rerankers import FastembedReranker
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.cli.gateway import (
    AUDIT,
    AUDIT_REWORDED,
    RECORDS_DOC,
    THROUGHPUT,
    cache_demo,
)

SLOW = {"call_timeout_ms": 8000}


def one_slot(tmp_path: Path, slow: FakeProvider, **options: Any) -> CacheApi:
    providers = {**{n: FakeProvider(n) for n in MODELS}, "small": slow}
    return cache_app(
        tmp_path, providers=providers, resilience=SLOW,
        app_options={"max_concurrent_answers": 1}, **options,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("route", "body"),
    [
        ("/v1/answers/stream", {"question": PASSWORDS}),
        ("/v1/answer-jobs", {"question": PASSWORDS}),
        ("/v1/answer-batches", {"items": [{"question": PASSWORDS}]}),
    ],
)
def test_a_stream_a_job_and_a_batch_hold_their_slot_while_they_work(
    tmp_path: Path, route: str, body: dict[str, Any]
) -> None:
    slow = FakeProvider("small", mode="slow")
    api = one_slot(tmp_path, slow)
    thread = threading.Thread(target=lambda: api.client.post(route, json=body, headers=api.token()))
    thread.start()
    try:
        wait_until(lambda: len(slow.calls) >= 1)
        assert api.ask(PASSWORDS, who="bia").status_code == 429
    finally:
        slow.release()
        thread.join()
    wait_until(lambda: api.ask(PASSWORDS, who="bia").status_code == 200)


def test_the_limit_is_taken_atomically_and_a_batch_gets_what_is_free() -> None:
    limit = ConcurrencyLimit(3)
    assert limit.take() == 1
    assert limit.take(10) == 2
    with pytest.raises(ConcurrencyLimitError, match="limit 3"):
        limit.take()
    limit.give(2)
    assert limit.take(1) == 1
    with pytest.raises(ValueError, match="at least 1"):
        ConcurrencyLimit(0)


def test_a_model_that_finds_no_evidence_is_asked_again_next_time(tmp_path: Path) -> None:
    providers = {name: FakeProvider(name, text="NO_EVIDENCE") for name in MODELS}
    api = cache_app(tmp_path, providers=providers)
    assert api.ask(PASSWORDS).json()["grounded"] is False
    assert api.ask(PASSWORDS).json()["cache"] is None


def test_an_unreadable_corpus_version_means_no_cache_not_a_failed_request(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)

    def broken(collection: str) -> str:
        raise OSError("database down")

    api.answers._index.version = broken  # type: ignore[attr-defined]
    response = api.ask(PASSWORDS)
    assert response.status_code == 200
    assert response.json()["cache"] is None


def test_a_prompt_too_large_is_a_status_on_the_stream_route_too(tmp_path: Path) -> None:
    api = cache_app(tmp_path, answers_options={"max_prompt_tokens": 120})
    response = api.client.post(
        "/v1/answers/stream", json={"question": PASSWORDS}, headers=api.token()
    )
    assert response.status_code == 422
    (item,) = api.batch([{"question": PASSWORDS}]).json()["items"]
    assert item["status"] == 422
    assert api.used() == 0


def test_cache_entries_of_one_namespace_are_invisible_to_another() -> None:
    store, embedder = InMemoryAnswerCache(), HashingEmbedder()
    AnswerCaching(store, embedder=embedder, threshold=0.9, namespace="a:").save("s", "q", entry())
    assert AnswerCaching(store, embedder=embedder, threshold=0.9, namespace="a:").lookup("s", "q")
    other = AnswerCaching(store, embedder=embedder, threshold=0.9, namespace="b:")
    assert other.lookup("s", "q") is None


@pytest.mark.parametrize("threshold", [0.0, 1.5, -1.0])
def test_a_threshold_that_is_not_a_similarity_is_refused(threshold: float) -> None:
    with pytest.raises(ValueError, match="cosine"):
        AnswerCaching(InMemoryAnswerCache(), embedder=HashingEmbedder(), threshold=threshold)


def test_guard_terms_are_identifiers_numbers_and_negations() -> None:
    assert guard_terms("Does AC-7 apply to v2.1 within 30 days?") == ("ac-7", "v2.1", "30")
    assert guard_terms("Don\u2019t we notify?") == guard_terms("Do we not notify?") == ("not",)
    assert guard_terms("Who is notified without delay?") == ("without",)
    assert guard_terms("How long are logs retained?") == ()


def test_the_bedrock_flag_reaches_both_places_that_build_the_adapter(
    monkeypatch: pytest.MonkeyPatch, aws_env: None
) -> None:
    for name, value in {
        "APPCONFIG_APPLICATION": "a", "APPCONFIG_ENVIRONMENT": "e", "APPCONFIG_PROFILE": "p",
        "PROMPT_ID_RAG_ANSWER": "r", "PROMPT_ID_QUERY_PLANNER": "q", "CONVERSATIONS_TABLE": "c",
        "RERANK_MODEL_ARN": "arn:aws:bedrock:us-east-1::foundation-model/rerank",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    for flag, expected in (("1", True), ("0", False)):
        monkeypatch.setenv("BEDROCK_PROMPT_CACHING", flag)
        _, providers = composition_gateway.catalog_and_providers("aws")
        llm = composition_api._rag_aws()[0]
        for adapter in (providers.provider("amazon.nova-lite-v1:0"), llm):
            system = adapter._request([], "s", 1, 0.0)["system"]  # type: ignore[attr-defined]
            assert (len(system) == 2) is expected


def test_the_cache_is_off_on_aws_and_when_asked(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    adapters: Any = type("A", (), {"embedder": HashingEmbedder()})()
    monkeypatch.setenv("DATABASE_URL", database_url)
    assert composition_api.answer_cache("aws", adapters) is None
    assert composition_api.answer_cache("local", adapters) is not None
    monkeypatch.setenv("SEMANTIC_CACHE_THRESHOLD", "off")
    caching = composition_api.answer_cache("local", adapters)
    assert caching is not None
    assert caching._threshold is None
    monkeypatch.setenv("ANSWER_CACHE", "off")
    assert composition_api.answer_cache("local", adapters) is None


def test_retention_purges_old_cached_answers(database_url: str) -> None:
    db = connect(database_url)
    try:
        db.run(
            "INSERT INTO answer_cache (scope, key, entry, created_at)"
            " VALUES ('retention-test', 'k', '{}', :at)",
            at=datetime.now(UTC) - timedelta(days=31),
        )
        retention("local", audit_log("local")).execute()
        assert db.run("SELECT count(*) FROM answer_cache WHERE scope = 'retention-test'") == [[0]]
    finally:
        db.run("DELETE FROM answer_cache WHERE scope = 'retention-test'")  # also when it failed
        db.close()


def test_the_cache_demo_passes_against_deterministic_models(tmp_path: Path) -> None:
    documents = [
        ("files/a.md", "identity", "Security audit logs are retained for one year."),
        ("files/b.md", "identity", "The minimum password length is 14 characters."),
        (RECORDS_DOC, "records-management", "record,keep\njob applicant resumes,18 months\n"),
        ("files/d.md", "identity", " ".join(THROUGHPUT)),
    ]
    api = cache_app(
        tmp_path,
        documents=documents,
        embedder=ScriptedEmbedder({AUDIT_REWORDED: (AUDIT, 0.98)}),
    )
    users = {"ana": ["employee"], "caio": ["compliance-analyst"]}
    app = create_app(
        answers=api.answers, ingest=api.ingest, gateway=api.client.app.state.gateway,  # type: ignore[attr-defined]
        identity=api.identity, issuer=api.identity, dev_users=users,
    )  # fmt: skip
    lines: list[str] = []
    out = tmp_path / "evidence"
    assert cache_demo(TestClient(app), out, progress=lines.append, large="large") == 0, "\n".join(
        lines
    )
    text = (out / "cache-demo.md").read_text()
    assert "cache (semantic, 0.98)" in text
    assert "**NO**" not in text


def test_what_one_set_of_roles_was_told_is_not_what_another_gets(tmp_path: Path) -> None:
    """Also the direction the passage check cannot catch: the employee read less, so an analyst
    must not be served the employee's narrower answer."""
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    body = api.ask(PASSWORDS, who="caio", roles=("compliance-analyst",)).json()
    assert body["cache"] is None


def test_a_new_planner_prompt_version_invalidates(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    shutil.copytree(ROOT / "prompts", prompts)
    api = cache_app(tmp_path, prompts=prompts)
    api.ask(PASSWORDS)
    path = prompts / "query-planner.yaml"
    path.write_text(
        path.read_text().replace("Reply with one JSON object", "Return one JSON object")
    )
    assert api.ask(PASSWORDS).json()["cache"] is None


def test_a_hit_names_the_model_that_wrote_it_not_the_one_routed_now(tmp_path: Path) -> None:
    providers = {
        **{n: FakeProvider(n) for n in MODELS},
        "small": FakeProvider("small", mode="down"),
    }
    api = cache_app(tmp_path, providers=providers)
    first = api.ask(PASSWORDS).json()
    assert first["model"] == "large" or first["model"] == "backup"
    again = api.ask(PASSWORDS).json()
    assert again["model"] == again["cache"]["model"] == first["model"]
    (record,) = [e for e in api.audit.find(again["answer_id"]) if e.kind == "answer"]
    assert record.detail["model"] == first["model"]


def test_a_paraphrase_with_the_same_identifier_hits(tmp_path: Path) -> None:
    asked, reworded = "What does AC-7 require for passwords?", "For passwords, what does AC-7 ask?"
    api = cache_app(tmp_path, embedder=ScriptedEmbedder({reworded: (asked, 0.98)}))
    api.ask(asked)
    assert api.ask(reworded).json()["cache"]["kind"] == "semantic"


def test_a_stream_holds_its_estimate_in_the_quota_too(tmp_path: Path) -> None:
    held: list[int] = []

    class Spy(FakeProvider):
        def stream(self, *args: Any, **options: Any) -> Any:
            held.append(api.used())
            return super().stream(*args, **options)

    api = cache_app(
        tmp_path, providers={**{n: FakeProvider(n) for n in MODELS}, "small": Spy("small")}
    )
    done = dict(api.stream(PASSWORDS, max_tokens=1024))["done"]
    assert held[0] >= done["usage"]["estimated_prompt_tokens"] + 1024


def test_a_batch_item_says_when_the_model_failed_or_something_broke(tmp_path: Path) -> None:
    providers = {name: FakeProvider(name, mode="down") for name in MODELS}
    api = cache_app(tmp_path, providers=providers)
    (failed,) = api.batch([{"question": PASSWORDS}]).json()["items"]
    assert failed["status"] == 502
    assert failed["error"].startswith("model failed")

    def broken(*_: Any) -> Any:
        raise RuntimeError("disk full at /secret/path")

    api.answers._index.search = broken  # type: ignore[method-assign,assignment]
    (broke,) = api.batch([{"question": PASSWORDS}]).json()["items"]
    assert broke["status"] == 500
    assert "/secret/path" not in broke["error"]


def test_a_question_over_the_limit_is_refused_before_the_planner_runs(tmp_path: Path) -> None:
    """The planner prompt here fits the limit: only the early check keeps it from being called."""
    prompts = tmp_path / "prompts"
    shutil.copytree(ROOT / "prompts", prompts)
    (prompts / "query-planner.yaml").write_text(
        "name: query-planner\nversions:\n  - version: 1.0.0\n    status: approved\n"
        "    approval: test\n    variables: [history, question]\n    system: JSON\n"
        "    template: '{history} {question}'\n"
    )
    api = cache_app(tmp_path, prompts=prompts, answers_options={"max_prompt_tokens": 120})
    assert api.ask(PASSWORDS).status_code == 422
    assert api.calls() == 0


def test_numbers_are_signed_and_ordered() -> None:
    assert guard_terms("Change the limit from 30 to 90") != guard_terms("Change it from 90 to 30")
    assert guard_terms("Set the offset to -5") != guard_terms("Set the offset to 5")
    assert guard_terms("Set it to \u22125") == guard_terms("Set it to -5") == ("-5",)
    assert guard_terms("What does AC-7 say about a SEV-1?") == ("ac-7", "sev-1")


class Stopped(FakeProvider):
    """A model that ran out of its max_tokens, on both routes."""

    def complete(self, *args: Any, **options: Any) -> Any:
        return replace(super().complete(*args, **options), stop_reason="max_tokens")

    def stream(self, *args: Any, **options: Any) -> Any:
        yield from super().stream(*args, **options)
        return "max_tokens"


def test_an_answer_stopped_by_the_provider_says_it_was_cut(tmp_path: Path) -> None:
    providers = {name: Stopped(name) for name in MODELS}
    api = cache_app(tmp_path, providers=providers, threshold=None)
    assert api.ask(PASSWORDS).json()["truncated"] is True
    done = dict(api.stream(PASSWORDS, who="bia", max_tokens=200))["done"]
    assert done["truncated"] is True


@pytest.mark.parametrize(("reason", "expected"), [("length", "max_tokens"), ("stop", None)])
def test_the_adapters_report_why_a_stream_stopped(
    monkeypatch: pytest.MonkeyPatch, reason: str, expected: str | None
) -> None:
    lines = [{"message": {"content": "hi"}}, {"done": True, "done_reason": reason}]

    @contextmanager
    def post(self: OllamaChat, body: dict[str, Any]) -> Iterator[list[bytes]]:
        yield [json.dumps(line).encode() for line in lines]

    monkeypatch.setattr(OllamaChat, "_post", post)
    events = [
        {"contentBlockDelta": {"delta": {"text": "hi"}}},
        {"messageStop": {"stopReason": expected or "end_turn"}},
        {"metadata": {}},
    ]

    class Client:
        def converse_stream(self, **_: Any) -> dict[str, Any]:
            return {"stream": events}

    ollama = OllamaChat("http://127.0.0.1:1")
    for provider, stopped in (
        (ollama, expected),
        (BedrockConverse(Client(), "m"), expected or "end_turn"),
    ):
        chunks = provider.stream([Message("user", "q")], system="s", max_tokens=5)
        assert next(chunks) == "hi"
        with pytest.raises(StopIteration) as end:
            next(chunks)
        assert end.value.value == stopped


def test_a_batch_admits_only_what_can_start(tmp_path: Path) -> None:
    """Quota for one more request: the second item must not be refused because of a reservation the
    first one gives back before the second can run."""
    api = cache_app(
        tmp_path,
        limits={"tokens": {"amount": 100, "window_seconds": 3600}},
        app_options={"max_concurrent_answers": 1},
    )
    api.ask(PASSWORDS)  # 30 tokens, now cached
    out = api.batch([{"question": PASSWORDS}, {"question": PASSWORDS}]).json()["items"]
    assert [i["status"] for i in out] == [200, 200]


def test_two_turns_of_one_conversation_are_not_run_in_parallel(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    turn = {"question": PASSWORDS, "conversation_id": "same"}
    response = api.batch([turn, turn])
    assert response.status_code == 422
    assert "conversation_id" in str(response.json()["detail"])
    assert api.calls() == 0
    other = {**turn, "conversation_id": "other"}
    assert api.batch([turn, other]).status_code == 200


def test_another_embedding_or_reranking_model_does_not_reuse_the_cache(tmp_path: Path) -> None:
    assert OllamaEmbedder("http://127.0.0.1:1", "a-model").model == "a-model"
    assert FastembedReranker("a-reranker").model == "a-reranker"
    for part in ("_embedder", "_reranker"):
        api = cache_app(tmp_path)
        api.ask(PASSWORDS)
        getattr(api.answers, part).model = "another"
        assert api.ask(PASSWORDS).json()["cache"] is None, part
