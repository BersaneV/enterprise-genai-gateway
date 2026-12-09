"""AnswerQuestion: plan the query, retrieve (hybrid + RRF), rerank, prompt, generate, cite.

Citations always come from retrieval, never from the model's text: the model only writes [n]
markers that point at them. Sources are final before generation starts, so a stream can show them
first and the final answer carries the same list.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace

from genai_platform.application.ports import (
    AccessDeniedError,
    AuditLog,
    ConversationStore,
    Embedder,
    GuardrailEngine,
    KeywordSearchable,
    LLMError,
    LLMProvider,
    LLMTimeoutError,
    PromptRegistry,
    Reranker,
    Routed,
    VectorIndex,
)
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.answers import (
    CLARIFY,
    NO_EVIDENCE,
    NO_EVIDENCE_MARKER,
    Answer,
    Citation,
    Message,
    PromptTemplate,
    QueryPlan,
    clarification_needed,
    numbered_context,
    reciprocal_rank_fusion,
)
from genai_platform.domain.documents import SearchHit, chunk_hash
from genai_platform.domain.governance import AuditEvent, LineageLink
from genai_platform.domain.guardrails import Finding, GuardResult

ANSWER_PROMPT = "rag-answer"
PLANNER_PROMPT = "query-planner"
MAX_QUERIES = 6
REFUSAL = "This request was blocked by the content policy ({reason})."
_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Caller:
    """What one request brings into the use case: who asks (their roles decide which passages may
    be read), which documents they limited the answer to, and the model the gateway chose for them.
    The default (no roles, no model) is a caller that predates authentication: no document RBAC and
    the use case's own model."""

    subject: str = "anonymous"
    roles: frozenset[str] | None = None
    llm: LLMProvider | None = None
    documents: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanEvent:
    plan: QueryPlan


@dataclass(frozen=True)
class SourcesEvent:
    citations: tuple[Citation, ...]
    confidence: float
    grounded: bool


@dataclass(frozen=True)
class TokenEvent:
    text: str


@dataclass(frozen=True)
class DoneEvent:
    answer: Answer


AnswerEvent = PlanEvent | SourcesEvent | TokenEvent | DoneEvent


@dataclass(frozen=True)
class _Prepared:
    plan: QueryPlan
    citations: tuple[Citation, ...]
    confidence: float
    template: PromptTemplate
    messages: tuple[Message, ...]
    links: tuple[LineageLink, ...] = ()


@dataclass
class _Release:
    """Release the model's text sentence by sentence: a sentence leaves only once it is complete,
    has passed the output guardrail and the reply has not turned into the NO_EVIDENCE marker.

    The split depends only on the text, never on how it was chunked, so a streamed answer and a
    synchronous one come out the same, and what was sent is always the final answer.
    """

    guard: GuardrailEngine | None
    sources: Sequence[str]
    query: str
    pending: str = ""
    released: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    marker: bool = False
    blocked: GuardResult | None = None

    @property
    def stopped(self) -> bool:
        return self.marker or self.blocked is not None

    def feed(self, chunk: str) -> list[str]:
        out: list[str] = []
        self.pending += chunk
        while not self.stopped and (boundary := _BOUNDARY.search(self.pending)):
            segment, self.pending = (
                self.pending[: boundary.end()],
                self.pending[boundary.end() :],
            )
            out += self._release(segment)
        if NO_EVIDENCE_MARKER in self.pending:  # stop reading the model early (_release decides)
            self.marker = True
        return out

    def finish(self) -> list[str]:
        if self.stopped or not self.pending:
            return []
        segment, self.pending = self.pending.rstrip(), ""
        return self._release(segment)

    def _release(self, segment: str) -> list[str]:
        if NO_EVIDENCE_MARKER in segment:
            self.marker = True
            return []
        if not segment.strip():
            if not self.released:
                return []  # leading blank lines
        elif self.guard is not None:
            checked = self.guard.check_output(segment, self.sources, self.query)
            self.findings += checked.findings
            if not checked.allowed:
                self.blocked = checked
                return []
            segment = checked.text
        self.released.append(segment)
        return [segment]


def parse_plan(question: str, raw: str) -> QueryPlan:
    """Read the planner's JSON; anything unusable falls back to the question as is."""
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        data = json.loads(match.group(0)) if match else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}

    def strings(key: str) -> tuple[str, ...]:
        items = data.get(key)
        if not isinstance(items, list):
            return ()
        return tuple(s.strip() for s in items if isinstance(s, str) and s.strip())[:3]

    rewritten = data.get("rewritten")
    rewritten = rewritten.strip() if isinstance(rewritten, str) and rewritten.strip() else question
    return QueryPlan(question, rewritten, strings("expansions"), strings("sub_questions"))


class AnswerQuestion:
    def __init__(  # noqa: PLR0913 - ports plus tuning knobs, keyword-only
        self,
        *,
        llm: LLMProvider,
        embedder: Embedder,
        index: VectorIndex,
        reranker: Reranker,
        prompts: PromptRegistry,
        conversations: ConversationStore,
        collection: str,
        candidates: int = 20,
        top_k: int = 5,
        min_relevance: float = 0.1,
        max_context_tokens: int = 2500,
        history_messages: int = 6,
        max_attempts: int = 3,
        backoff_seconds: float = 0.5,
        sleep: Callable[[float], None] = time.sleep,
        guardrails: GuardrailEngine | None = None,
        audit: AuditLog | None = None,
        access: AccessPolicy | None = None,
    ) -> None:
        self._access = access
        self._llm, self._embedder, self._index = llm, embedder, index
        self._reranker, self._prompts, self._conversations = reranker, prompts, conversations
        self._collection, self._candidates, self._top_k = collection, candidates, top_k
        self._min_relevance, self._max_context = min_relevance, max_context_tokens
        self._history_messages = history_messages
        self._attempts, self._backoff, self._sleep = max_attempts, backoff_seconds, sleep
        self._guard, self._audit = guardrails, audit

    @property
    def model(self) -> str:
        return self._llm.model

    def execute(
        self,
        question: str,
        conversation_id: str | None = None,
        max_tokens: int = 512,
        caller: Caller | None = None,
    ) -> Answer:
        """Synchronous answer (one model call for the plan, one for the answer)."""
        who = caller or Caller()
        llm = who.llm or self._llm

        def generate(prepared: _Prepared) -> Iterator[str]:
            completion = self._retry(
                lambda: llm.complete(
                    prepared.messages, system=prepared.template.system, max_tokens=max_tokens
                )
            )
            yield completion.text

        for event in self._answer(question, conversation_id, generate, who):
            if isinstance(event, DoneEvent):
                return event.answer
        raise AssertionError("unreachable")

    def stream(
        self,
        question: str,
        conversation_id: str | None = None,
        max_tokens: int = 512,
        caller: Caller | None = None,
    ) -> Iterator[AnswerEvent]:
        """Plan, then sources, then the answer sentence by sentence, then the final answer."""
        who = caller or Caller()
        llm = who.llm or self._llm
        return self._answer(
            question, conversation_id, lambda p: self._stream(p, max_tokens, llm), who
        )

    def _answer(
        self,
        question: str,
        conversation_id: str | None,
        generate: Callable[[_Prepared], Iterator[str]],
        who: Caller,
    ) -> Iterator[AnswerEvent]:
        llm = who.llm or self._llm
        answer_id = uuid.uuid4().hex
        checked = self._guard.check_input(question) if self._guard else None
        asked = checked.text if checked else question
        noted = checked.findings if checked else ()
        if checked is not None and not checked.allowed:
            plan = QueryPlan(asked, asked)
            text = REFUSAL.format(reason=checked.reason)
            answer = Answer(text, (), 0.0, False, plan, "", False, answer_id, asked, True, noted)
            yield from self._final(
                answer, conversation_id, None, llm, "input_blocked", checked.reason
            )
            return
        prepared = self._prepare(asked, conversation_id, who)
        if isinstance(prepared, Answer):
            answer = replace(prepared, id=answer_id, question=asked, findings=noted)
            yield from self._final(answer, conversation_id, None, llm)
            return
        yield PlanEvent(prepared.plan)
        yield SourcesEvent(prepared.citations, prepared.confidence, grounded=True)
        sources = [c.parent_text or c.text for c in prepared.citations if c.cited]
        release = _Release(self._guard, sources, asked)
        for chunk in generate(prepared):
            for segment in release.feed(chunk):
                yield TokenEvent(segment)
            if release.stopped:
                break
        for segment in release.finish():
            yield TokenEvent(segment)
        findings = (*noted, *release.findings)
        base = Answer("", (), prepared.confidence, False, prepared.plan, id=answer_id,
                      question=asked, findings=findings)  # fmt: skip
        if release.released:
            text = "".join(release.released)
            answer = replace(base, text=text, citations=prepared.citations, grounded=True,
                             prompt=prepared.template.ref)  # fmt: skip
        elif release.blocked is not None:
            answer = replace(base, text=REFUSAL.format(reason=release.blocked.reason), blocked=True)
            yield TokenEvent(answer.text)
        else:  # the model said NO_EVIDENCE (or nothing)
            answer = replace(base, text=NO_EVIDENCE)
            yield TokenEvent(answer.text)
        if release.blocked is not None:
            self._record("output_blocked", answer_id, release.blocked.reason)
        yield DoneEvent(self._remember(conversation_id, asked, answer, llm, prepared.links))

    def _final(  # noqa: PLR0913, PLR0917 - one record of what a short-circuited answer needs
        self,
        answer: Answer,
        conversation_id: str | None,
        links: Sequence[LineageLink] | None,
        llm: LLMProvider,
        kind: str = "",
        reason: str = "",
    ) -> Iterator[AnswerEvent]:
        """A short-circuited answer (blocked, clarification, no evidence) as a complete stream."""
        yield PlanEvent(answer.plan)
        yield SourcesEvent((), answer.confidence, grounded=False)
        yield TokenEvent(answer.text)
        if kind:
            self._record(kind, answer.id, reason)
        yield DoneEvent(self._remember(conversation_id, answer.question, answer, llm, links or ()))

    def _record(self, kind: str, subject: str, reason: str, **detail: object) -> None:
        if self._audit:
            self._audit.record(AuditEvent(kind, subject, reason, detail))

    # -- steps -----------------------------------------------------------------------------

    def _prepare(
        self, question: str, conversation_id: str | None, who: Caller
    ) -> _Prepared | Answer:
        history = self._conversations.history(conversation_id) if conversation_id else []
        history = history[-self._history_messages :]
        if clarification_needed(question, history):
            plan = QueryPlan(question, question)
            return Answer(CLARIFY, (), 0.0, False, plan, clarification=True)
        plan = self._plan(question, history, who.llm or self._llm)
        hits = self._permitted(self._retrieve(plan, bool(who.documents)), who)
        # Rerank against the user's words; the rewrite is only needed to resolve a follow-up.
        # (Measured: reranking on the rewrite dropped a correct passage from 0.99 to 0.01.)
        target = plan.rewritten if history else question
        ranked = self._reranker.rerank(target, [h.text for h in hits], self._top_k)
        kept = [(hits[i], score) for i, score in ranked if score >= self._min_relevance]
        if not kept:
            best = max((score for _, score in ranked), default=0.0)
            return Answer(NO_EVIDENCE, (), round(best, 3), False, plan)
        links = tuple(
            LineageLink(
                n,
                h.doc_id,
                h.metadata.get("version", ""),
                h.metadata.get("content_hash", ""),
                chunk_hash(h.text, h.parent_text),
                self._redact(h.text),
            )
            for n, (h, _) in enumerate(kept, 1)
        )
        # Passages are masked before the model or the user sees them (corpus PII never leaves).
        citations = tuple(
            Citation(
                n,
                h.doc_id,
                self._redact(h.text),
                self._redact(h.parent_text) if h.parent_text else None,
                round(score, 3),
                {k: self._redact(v) for k, v in h.metadata.items()},
            )
            for n, (h, score) in enumerate(kept, 1)
        )
        template = self._prompts.get(ANSWER_PROMPT)
        context = numbered_context(citations, self._max_context)
        citations = tuple(
            replace(c, cited=f"[{c.number}] {c.doc_id}\n" in context) for c in citations
        )
        prompt = template.render(context=context, question=question)
        messages = (*history, Message("user", prompt))
        log.info("prompt_used %s collection=%s", template.ref, self._collection)
        return _Prepared(plan, citations, citations[0].score, template, messages, links)

    def _redact(self, text: str) -> str:
        return self._guard.redact(text) if self._guard else text

    def _permitted(self, hits: list[SearchHit], who: Caller) -> list[SearchHit]:
        """Keep the passages the caller's roles may read (a passage they may not read is dropped
        before it can reach the model, the answer or the citations). A document the caller asked for
        by name and may not read is refused outright, and the refusal is audited."""
        if self._access is None or who.roles is None:
            return hits
        roles = who.roles
        allowed = [h for h in hits if self._access.allows_any(roles, h.metadata.get("domain", ""))]
        if who.documents:
            wanted = set(who.documents)
            seen = {h.doc_id for h in hits} & wanted
            denied = sorted(seen - {h.doc_id for h in allowed})
            if denied:
                shown = ", ".join(sorted(roles)) or "(none)"
                if self._audit:
                    detail = {"kind": "document", "resource": denied[0], "roles": sorted(roles)}
                    reason = f"document {denied[0]} is not available to {shown}"
                    self._audit.record(AuditEvent("access_denied", who.subject, reason, detail))
                raise AccessDeniedError(
                    f"document {denied[0]!r} is not available to role(s) {shown}",
                    kind="document", resource=denied[0],
                )  # fmt: skip
            allowed = [h for h in allowed if h.doc_id in wanted]
        return allowed

    def _plan(self, question: str, history: Sequence[Message], llm: LLMProvider) -> QueryPlan:
        """Rewrite (standalone, with history), expand and decompose; degrade to the question."""
        template = self._prompts.get(PLANNER_PROMPT)
        transcript = "\n".join(f"{m.role}: {m.content}" for m in history) or "(none)"
        prompt = template.render(history=transcript, question=question)
        try:
            raw = self._retry(
                lambda: llm.complete(
                    [Message("user", prompt)], system=template.system, max_tokens=256
                )
            ).text
        except LLMError as error:
            log.warning("query planning failed, searching the question as is: %s", error)
            return QueryPlan(question, question)
        return parse_plan(question, raw)

    def _retrieve(self, plan: QueryPlan, scoped: bool = False) -> list[SearchHit]:
        """Vector and keyword rankings for every planned query, fused with RRF. A request scoped to
        named documents looks deeper, since most candidates will belong to other documents."""
        queries = plan.queries[:MAX_QUERIES]
        found: dict[tuple[str, str], SearchHit] = {}
        rankings: list[list[tuple[str, str]]] = []
        for query, vector in zip(queries, self._embedder.embed(queries), strict=True):
            n = self._candidates * (5 if scoped else 1)
            results = [self._index.search(self._collection, vector, n)]
            if isinstance(self._index, KeywordSearchable):
                results.append(self._index.keyword_search(self._collection, query, n))
            for hits in results:
                rankings.append([(h.doc_id, h.text) for h in hits])
                for h in hits:
                    found.setdefault((h.doc_id, h.text), h)
        fused = reciprocal_rank_fusion(rankings)[: self._candidates * (5 if scoped else 1)]
        return [found[key] for key, _ in fused]

    def _remember(
        self,
        conversation_id: str | None,
        question: str,
        answer: Answer,
        llm: LLMProvider,
        links: Sequence[LineageLink] = (),
    ) -> Answer:
        """Store the turn (masked) and the answer's audit record with its lineage."""
        if self._audit:
            detail = {
                "question": question,
                "prompt": answer.prompt,
                "model": llm.model,
                "policy": self._guard.policy_version if self._guard else "",
                "grounded": answer.grounded,
                "blocked": answer.blocked,
                "findings": [asdict(f) for f in answer.findings],
                "links": [asdict(link) for link in links if answer.grounded],
            }
            if isinstance(llm, Routed):  # the trail of the gateway's decisions for this request
                detail["route"] = asdict(llm.info())
            self._audit.record(AuditEvent("answer", answer.id, "", detail))
        if conversation_id:
            reply = Message("assistant", answer.text, answer.prompt or None)
            self._conversations.append(conversation_id, [Message("user", question), reply])
        return answer

    # -- retries ---------------------------------------------------------------------------

    def _retry[T](self, call: Callable[[], T]) -> T:
        """Retry timeouts with exponential backoff; other model errors fail at once."""
        for attempt in range(1, self._attempts + 1):
            try:
                return call()
            except LLMTimeoutError:
                if attempt == self._attempts:
                    raise
                self._sleep(self._backoff * 2 ** (attempt - 1))
        raise AssertionError("unreachable")

    def _stream(self, prepared: _Prepared, max_tokens: int, llm: LLMProvider) -> Iterator[str]:
        """Stream the answer; a timeout before the first token is retried like any call."""
        for attempt in range(1, self._attempts + 1):
            chunks = llm.stream(
                prepared.messages, system=prepared.template.system, max_tokens=max_tokens
            )
            try:
                first = next(chunks, None)
            except LLMTimeoutError:
                if attempt == self._attempts:
                    raise
                self._sleep(self._backoff * 2 ** (attempt - 1))
                continue
            if first is not None:
                yield first
                yield from chunks
            return
