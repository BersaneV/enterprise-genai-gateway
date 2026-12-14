"""Oracle (5b, tokens): estimated before the model call and counted after it, in the response, the
audit log and the quota; the prompt stays under the configured limit without losing the citations of
the passages sent; the answer has a size limit."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from doubles_cache import CacheApi, cache_app
from doubles_gateway import MODELS, PASSWORDS, FakeProvider

from genai_platform.domain.answers import Citation, Message, numbered_context

LONG = " ".join(
    f"Password rotation rule {n}: employees rotate passwords every 90 days and never reuse one."
    for n in range(40)
)
LONG_DOCS = [(f"files/policies/password-{n}.md", "identity", f"Guide {n}. {LONG}") for n in range(5)]


def tokens(text: str) -> int:
    return math.ceil(len(text) / 4)


def prompt_of(call: dict[str, Any]) -> int:
    """The estimate of what one provider call sent: system prompt and every message."""
    return tokens(call["system"]) + sum(tokens(m.content) for m in call["messages"])


def answer_calls(api: CacheApi) -> list[dict[str, Any]]:
    return [c for c in api.small.calls if "knowledge assistant" in c["system"]]


class Spy(FakeProvider):
    """Records how much of the quota is taken at the moment of each answer call."""

    api: CacheApi | None = None

    def __init__(self, model: str, **options: Any) -> None:
        super().__init__(model, **options)
        self.held: list[int] = []

    def _enter(self, messages: Sequence[Message], system: str) -> None:
        if self.api and "knowledge assistant" in system:
            self.held.append(self.api.used())
        super()._enter(messages, system)


# --- counting and estimating ------------------------------------------------------------------------


def test_usage_is_in_the_response_the_audit_log_and_the_quota(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    body = api.ask(PASSWORDS).json()
    (call,) = answer_calls(api)
    usage = body["usage"]
    assert usage["estimated_prompt_tokens"] == prompt_of(call)
    # the double reports 10 in and 5 out for the planning call and for the answer call
    assert (usage["input_tokens"], usage["output_tokens"]) == (20, 10)
    assert api.used() == 30
    (record,) = [e for e in api.audit.find(body["answer_id"]) if e.kind == "answer"]
    assert record.detail["usage"] == usage


def test_a_stream_is_counted_like_what_the_quota_is_billed(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    done = dict(api.stream(PASSWORDS))["done"]
    usage = done["usage"]
    (call,) = answer_calls(api)
    assert usage["estimated_prompt_tokens"] == prompt_of(call)
    assert usage["input_tokens"] == 10 + prompt_of(call)  # planner reported, stream estimated
    assert usage["output_tokens"] == 5 + tokens("".join(f"{w} " for w in api.small.text.split()))
    assert api.used() == usage["input_tokens"] + usage["output_tokens"]


def test_the_estimate_is_held_in_the_quota_before_the_model_is_called(tmp_path: Path) -> None:
    spy = Spy("small")
    api = cache_app(tmp_path, providers={**{n: FakeProvider(n) for n in MODELS}, "small": spy})
    spy.api = api
    body = api.ask(PASSWORDS, max_tokens=1024).json()
    (held,) = spy.held
    assert held >= body["usage"]["estimated_prompt_tokens"] + 1024
    assert api.used() == 30  # and settled to what was really used


# --- context pruning --------------------------------------------------------------------------------


def test_the_prompt_never_exceeds_the_limit_and_keeps_the_citations_of_what_it_sent(tmp_path: Path) -> None:  # fmt: skip
    wordy = "Employees rotate passwords every 90 days [1]. " * 20
    providers = {name: FakeProvider(name, text=wordy) for name in MODELS}
    api = cache_app(
        tmp_path, providers=providers, documents=LONG_DOCS,
        answers_options={"max_prompt_tokens": 700},
    )  # fmt: skip
    cid = None
    for turn in range(4):  # the history grows and must be pruned too
        question = f"How often do employees rotate passwords in guide {turn}?"
        extra: dict[str, Any] = {"conversation_id": cid} if cid else {}
        body = api.ask(question, **extra).json()
        cid = body["conversation_id"]
        call = answer_calls(api)[-1]
        prompt = call["messages"][-1].content
        assert prompt_of(call) <= 700, turn
        assert body["usage"]["estimated_prompt_tokens"] == prompt_of(call)
        sent = set(re.findall(r"^\[(\d+)\] ", prompt, re.MULTILINE))
        assert sent == {str(c["number"]) for c in body["citations"] if c["cited"]}
        assert "1" in sent
        for citation in body["citations"]:
            if citation["cited"]:
                assert f"[{citation['number']}] {citation['doc_id']}\n" in prompt
    for call in api.small.calls:  # the planning calls are pruned as well
        assert prompt_of(call) <= 700


def test_a_single_passage_larger_than_the_budget_is_cut_not_sent_whole() -> None:
    citation = Citation(1, "files/a.md", "word " * 2000, None, 0.9, {})
    context = numbered_context([citation], 100)
    assert context.startswith("[1] files/a.md\n") and tokens(context) <= 100
    assert "word word" in context


def test_a_question_that_cannot_fit_with_the_instructions_is_a_422_and_no_call(tmp_path: Path) -> None:  # fmt: skip
    api = cache_app(tmp_path, answers_options={"max_prompt_tokens": 120})
    response = api.ask(PASSWORDS)
    assert response.status_code == 422 and "prompt" in response.json()["detail"].lower()
    assert api.calls() == 0
    assert api.used() == 0


# --- response limit ---------------------------------------------------------------------------------


def test_the_answer_is_cut_at_the_requested_size(tmp_path: Path) -> None:
    text = "Passwords rotate every 90 days [1]. " * 200
    providers = {name: FakeProvider(name, text=text) for name in MODELS}
    api = cache_app(tmp_path, providers=providers, threshold=None)
    body = api.ask(PASSWORDS, max_tokens=64).json()
    assert 0 < tokens(body["answer"]) <= 64
    assert body["truncated"] is True
    done = dict(api.stream(PASSWORDS, who="bia", max_tokens=48))["done"]
    assert 0 < tokens(done["answer"]) <= 48 and done["truncated"] is True
    short = cache_app(tmp_path).ask(PASSWORDS).json()
    assert short["truncated"] is False


def test_the_server_caps_the_response_limit_of_a_request(tmp_path: Path) -> None:
    text = "Passwords rotate every 90 days [1]. " * 200
    providers = {name: FakeProvider(name, text=text) for name in MODELS}
    api = cache_app(tmp_path, providers=providers, answers_options={"max_answer_tokens": 32})
    sizes: list[int] = []
    original = api.small.complete

    def recording(messages: Any, **options: Any) -> Any:
        sizes.append(options["max_tokens"])
        return original(messages, **options)

    api.small.complete = recording  # type: ignore[method-assign]
    body = api.ask(PASSWORDS, max_tokens=1000).json()
    assert max(sizes[1:]) == 32  # the first call is the planner
    assert tokens(body["answer"]) <= 32
