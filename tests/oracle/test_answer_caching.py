"""Oracle (5b, cache): a repeated question does not call a language model and says it came from the
cache; a paraphrase above the threshold hits and a different question does not; and the cache never
crosses a permission boundary or outlives the corpus, the catalog, the prompt or the policy."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from doubles_cache import ACCESS, ANALYST, CacheApi, ScriptedEmbedder, cache_app, wait_until
from doubles_gateway import MODELS, PASSWORDS, PAYROLL, ROOT, FakeProvider

from genai_platform.application.rag import Caller
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.guardrails import Finding, GuardResult
from genai_platform.infrastructure.local.answer_cache import InMemoryAnswerCache

PAYROLL_DOC = "files/policies/payroll-retention.md"
PASSWORD_DOC = "files/policies/password-standard.md"
REWORDED = "Employees rotate passwords how often?"


def paraphrasing(cosine: float = 0.97, original: str = PASSWORDS, other: str = REWORDED) -> ScriptedEmbedder:  # fmt: skip
    return ScriptedEmbedder({other: (original, cosine)})


def fresh(response: Any) -> bool:
    assert response.status_code == 200, response.text
    return response.json()["cache"] is None


# --- the exact cache --------------------------------------------------------------------------------


def test_a_repeated_question_calls_no_model_and_says_it_came_from_the_cache(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    first = api.ask(PASSWORDS).json()
    assert first["cache"] is None
    calls, spent = api.calls(), api.used()
    second = api.ask(PASSWORDS).json()
    assert api.calls() == calls  # not even the planner
    assert second["cache"]["kind"] == "exact" and second["cache"]["model"] == "small"
    assert second["model"] == "small" and second["route"] is None
    assert second["answer"] == first["answer"] and second["citations"] == first["citations"]
    assert second["answer_id"] != first["answer_id"]
    assert second["usage"] == {"estimated_prompt_tokens": 0, "input_tokens": 0, "output_tokens": 0}
    assert api.used() == spent  # no model tokens charged for a hit


def test_the_hit_is_audited_with_its_origin_and_lineage(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    first = api.ask(PASSWORDS).json()
    second = api.ask(PASSWORDS, who="bia").json()
    (record,) = [e for e in api.audit.find(second["answer_id"]) if e.kind == "answer"]
    assert record.detail["cache"]["source"] == first["answer_id"]
    assert record.detail["usage"]["input_tokens"] == 0 and "route" not in record.detail
    lineage = api.client.get(
        f"/v1/answers/{second['answer_id']}/lineage", headers=api.token("bia")
    ).json()
    assert lineage["cached"] is True and lineage["links"][0]["doc_id"] == PASSWORD_DOC
    assert first["answer_id"] not in str(lineage)  # someone else's answer id is not handed out


def test_case_and_spacing_do_not_matter_to_the_hash(tmp_path: Path) -> None:
    api = cache_app(tmp_path, threshold=None)
    api.ask(PASSWORDS)
    assert api.ask("  " + PASSWORDS.upper().replace(" ", "  ")).json()["cache"]["kind"] == "exact"


def test_a_stream_hit_has_no_planning_and_the_same_answer(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    first = dict(api.stream(PASSWORDS))["done"]
    calls = api.calls()
    events = api.stream(PASSWORDS)
    assert api.calls() == calls
    assert "plan" not in [name for name, _ in events]
    done = dict(events)["done"]
    assert done["cache"]["kind"] == "exact" and done["route"] is None
    assert done["answer"] == first["answer"]
    assert "".join(d["text"] for n, d in events if n == "token") == done["answer"]


def test_a_cached_answer_still_counts_against_the_rate_limit_and_the_quota(tmp_path: Path) -> None:
    limits = {"requests": {"amount": 2, "window_seconds": 60}}
    api = cache_app(tmp_path, limits=limits)
    api.ask(PASSWORDS)
    assert api.ask(PASSWORDS).json()["cache"]["kind"] == "exact"
    assert api.ask(PASSWORDS).status_code == 429
    spent = cache_app(tmp_path, limits={"tokens": {"amount": 40, "window_seconds": 3600}})
    spent.ask(PASSWORDS)  # 30 tokens
    spent.ask("Who shares passwords between employees?")  # 60 tokens: over
    assert spent.ask(PASSWORDS).status_code == 429


def test_a_cache_that_fails_never_fails_the_request(tmp_path: Path) -> None:
    class Broken:
        def get(self, *_: Any) -> Any:
            raise OSError("cache down")

        nearest = put = get

    api = cache_app(tmp_path, store=Broken())
    assert fresh(api.ask(PASSWORDS))
    assert fresh(api.ask(PASSWORDS))


# --- the semantic cache -----------------------------------------------------------------------------


def test_a_paraphrase_above_the_threshold_hits(tmp_path: Path) -> None:
    api = cache_app(tmp_path, embedder=paraphrasing(0.97))
    first = api.ask(PASSWORDS).json()
    calls = api.calls()
    body = api.ask(REWORDED).json()
    assert api.calls() == calls
    assert body["cache"]["kind"] == "semantic"
    assert abs(body["cache"]["similarity"] - 0.97) < 1e-6
    assert body["answer"] == first["answer"] and body["question"] == REWORDED
    assert body["plan"] == {"original": REWORDED, "rewritten": REWORDED, "expansions": [], "sub_questions": []}  # fmt: skip


def test_the_threshold_is_configurable_and_semantic_can_be_off(tmp_path: Path) -> None:
    strict = cache_app(tmp_path, embedder=paraphrasing(0.97), threshold=0.99)
    strict.ask(PASSWORDS)
    assert fresh(strict.ask(REWORDED))
    off = cache_app(tmp_path, embedder=paraphrasing(1.0), threshold=None)
    off.ask(PASSWORDS)
    assert fresh(off.ask(REWORDED))


def test_a_different_question_does_not_hit(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    assert fresh(api.ask("Are passwords ever shared between employees?"))


def test_different_identifiers_or_a_negation_never_match_semantically(tmp_path: Path) -> None:
    for original, other in [
        ("What does AC-7 require for passwords?", "What does AC-2 require for passwords?"),
        ("Are passwords shared between employees?", "Are passwords not shared between employees?"),
        ("Can employees share passwords?", "Can't employees share passwords?"),
        ("Are passwords rotated every 90 days?", "Are passwords rotated every 30 days?"),
    ]:
        api = cache_app(tmp_path, embedder=paraphrasing(1.0, original, other))
        assert fresh(api.ask(original)), original
        assert fresh(api.ask(other)), other


# --- never across a permission boundary -------------------------------------------------------------


def test_an_answer_from_a_restricted_document_is_never_served_to_who_may_not_read_it(tmp_path: Path) -> None:  # fmt: skip
    reworded = "Payroll records are retained how long before being destroyed?"
    api = cache_app(tmp_path, embedder=paraphrasing(1.0, PAYROLL, reworded))
    analyst = api.ask(PAYROLL, who="caio", roles=ANALYST).json()
    assert analyst["grounded"] and analyst["citations"][0]["doc_id"] == PAYROLL_DOC
    for question in (PAYROLL, reworded):
        body = api.ask(question).json()
        assert body["cache"] is None
        assert PAYROLL_DOC not in [c["doc_id"] for c in body["citations"]]
    # and the other way round: what an employee was told is not what the analyst gets
    other = cache_app(tmp_path)
    other.ask(PAYROLL)
    body = other.ask(PAYROLL, who="caio", roles=ANALYST).json()
    assert body["cache"] is None and body["citations"][0]["doc_id"] == PAYROLL_DOC


def test_a_store_that_ignores_the_scope_still_cannot_leak_a_document(tmp_path: Path) -> None:
    class Leaky(InMemoryAnswerCache):
        entry: Any = None

        def put(self, scope: str, key: str, vector: Sequence[float] | None, entry: Any) -> None:
            self.entry = self.entry or entry

        def get(self, scope: str, key: str) -> Any:
            return self.entry

    api = cache_app(tmp_path, store=Leaky())
    api.ask(PAYROLL, who="caio", roles=ANALYST)
    body = api.ask(PAYROLL).json()
    assert body["cache"] is None
    assert PAYROLL_DOC not in [c["doc_id"] for c in body["citations"]]


def test_a_caller_with_no_identity_does_not_share_with_a_caller_with_no_role(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    everything = api.answers.execute(PAYROLL, None, 512, Caller())
    assert everything.citations
    nothing = api.answers.execute(PAYROLL, None, 512, Caller("x", frozenset()))
    assert nothing.cache is None and nothing.citations == ()


def test_the_documents_asked_for_the_length_and_the_model_are_part_of_the_key(tmp_path: Path) -> None:  # fmt: skip
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    assert fresh(api.ask(PASSWORDS, documents=[PASSWORD_DOC]))
    assert not fresh(api.ask(PASSWORDS, documents=[PASSWORD_DOC]))
    assert fresh(api.ask(PASSWORDS, max_tokens=64))
    assert fresh(api.ask(PASSWORDS, model="backup"))
    assert api.ask(PASSWORDS, model="large").status_code == 403  # RBAC before any cache


# --- never older than what it was built from --------------------------------------------------------


def test_ingesting_a_document_invalidates(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    api.add_document("files/policies/new.md", "Contractors rotate passwords every 30 days.")
    assert fresh(api.ask(PASSWORDS))


def test_uploading_a_document_invalidates(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    upload = api.client.post(
        "/v1/documents",
        files={"file": ("rotation.md", b"Passwords of administrators rotate every 30 days.")},
        headers=api.token(),
    ).json()
    url = f"/v1/documents/{upload['id']}"
    wait_until(lambda: api.client.get(url, headers=api.token()).json()["status"] == "indexed")
    assert fresh(api.ask(PASSWORDS))


def test_editing_the_catalog_invalidates(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    text = api.catalog_path.read_text()
    edited = text.replace("version: 1.0.0", "version: 1.0.1")
    assert edited != text
    api.catalog_path.write_text(edited)
    assert fresh(api.ask(PASSWORDS))


def test_a_new_prompt_version_invalidates(tmp_path: Path) -> None:
    prompts = tmp_path / "prompts"
    shutil.copytree(ROOT / "prompts", prompts)
    api = cache_app(tmp_path, prompts=prompts)
    api.ask(PASSWORDS)
    path = prompts / "rag-answer.yaml"
    path.write_text(path.read_text().replace("at most four sentences", "at most three sentences"))
    assert fresh(api.ask(PASSWORDS))


def test_a_changed_access_or_guardrail_policy_does_not_reuse_the_cache(tmp_path: Path) -> None:
    class Guard:
        def __init__(self, version: str) -> None:
            self.policy_version = version

        def check_input(self, text: str) -> GuardResult:
            return GuardResult(True, text)

        def check_output(self, text: str, sources: Sequence[str], query: str = "") -> GuardResult:
            return GuardResult(True, text)

        def redact(self, text: str, mode: str = "anonymize") -> str:
            return text

    narrower = AccessPolicy({**ACCESS.roles, "employee": frozenset({"identity"})})
    for changed in ({"access": narrower}, {"guardrails": Guard("2")}):
        store = InMemoryAnswerCache()
        before = cache_app(tmp_path, store=store, guardrails=Guard("1"))
        index = before.answers._index  # the same corpus, another process with another policy
        before.ask(PASSWORDS)
        options: dict[str, Any] = {"guardrails": Guard("1"), **changed}
        after = cache_app(tmp_path, store=store, index=index, documents=[], **options)  # type: ignore[arg-type]
        assert fresh(after.ask(PASSWORDS)), list(changed)


# --- what is never cached ---------------------------------------------------------------------------


def test_a_conversation_never_reads_nor_feeds_the_cache(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    first = api.ask("Are passwords shared between employees?").json()
    cid = first["conversation_id"]
    api.ask(PASSWORDS, who="bia")  # cached, without history
    follow = api.ask(PASSWORDS, conversation_id=cid)
    assert fresh(follow)  # not read: the history may change what the question means
    other = cache_app(tmp_path)
    other.ask("Are passwords shared between employees?", conversation_id="c1")
    other.ask(PASSWORDS, conversation_id="c1")  # answered with ana's history
    assert fresh(other.ask(PASSWORDS, who="bia"))  # never written
    assert not fresh(other.ask(PASSWORDS, who="bia", conversation_id="c2"))  # c2 is empty


def test_no_evidence_is_never_cached_so_new_content_is_found(tmp_path: Path) -> None:
    question = "Which badge colour do visitors wear at reception?"
    api = cache_app(tmp_path)
    assert api.ask(question).json()["grounded"] is False
    calls = api.calls()
    assert fresh(api.ask(question))
    assert api.calls() > calls
    api.add_document("files/policies/visitors.md", "Visitors wear a yellow badge at reception.")
    assert api.ask(question).json()["grounded"] is True


def test_a_clarification_is_never_cached(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    assert api.ask("that?").json()["clarification"]
    assert fresh(api.ask("that?"))


def test_an_answer_the_guardrail_stopped_is_never_cached(tmp_path: Path) -> None:
    class Guard:
        policy_version = "1"

        def check_input(self, text: str) -> GuardResult:
            return GuardResult("forbidden" not in text, text, (Finding("forbidden_topic", "x"),) if "forbidden" in text else ())  # fmt: skip

        def check_output(self, text: str, sources: Sequence[str], query: str = "") -> GuardResult:
            if "secret" in text:
                return GuardResult(False, text, (Finding("toxicity", "secret"),))
            return GuardResult(True, text)

        def redact(self, text: str, mode: str = "anonymize") -> str:
            return text

    half = "Passwords rotate every 90 days [1]. The secret follows."
    providers = {name: FakeProvider(name, text=half) for name in MODELS}
    api = cache_app(tmp_path, providers=providers, guardrails=Guard())
    body = api.ask(PASSWORDS).json()
    assert "secret" not in body["answer"] and body["grounded"]
    assert fresh(api.ask(PASSWORDS))  # cut by the guardrail: the next request asks again
    assert api.ask("forbidden passwords question").json()["blocked"]
    assert fresh(api.ask("forbidden passwords question"))


def test_without_a_versioned_index_nothing_is_cached(tmp_path: Path) -> None:
    api: CacheApi = cache_app(tmp_path)
    api.answers._index.version = lambda collection: ""  # type: ignore[attr-defined]
    api.ask(PASSWORDS)
    assert fresh(api.ask(PASSWORDS))
