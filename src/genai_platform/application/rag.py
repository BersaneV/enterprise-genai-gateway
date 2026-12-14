"""AnswerQuestion: plan the query, retrieve (hybrid + RRF), rerank, prompt, generate, cite.

Citations always come from retrieval, never from the model's text: the model only writes [n]
markers that point at them. Sources are final before generation starts, so a stream can show them
first and the final answer carries the same list.

The prompt is pruned to stay under `max_prompt_tokens`, the answer is cut at its token limit, and a
question asked before may be answered from the cache without any model call (see `_scope` for what
makes two requests share an answer).
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
import uuid
from collections.abc import Callable, Generator, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import cast

from genai_platform.application.caching import AnswerCaching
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
    Versioned,
)
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.answers import (
    CLARIFY,
    NO_EVIDENCE,
    NO_EVIDENCE_MARKER,
    Answer,
    CacheHit,
    Citation,
    Message,
    PromptTemplate,
    PromptTooLargeError,
    QueryPlan,
    Usage,
    clarification_needed,
    cut_text,
    estimate_tokens,
    fit_history,
    numbered_context,
    prompt_tokens,
    reciprocal_rank_fusion,
)
from genai_platform.domain.cache import CachedAnswer, fingerprint
from genai_platform.domain.documents import SearchHit, chunk_hash
from genai_platform.domain.governance import AuditEvent, LineageLink
from genai_platform.domain.guardrails import Finding, GuardResult

ANSWER_PROMPT = "rag-answer"
PLANNER_PROMPT = "query-planner"
MAX_QUERIES = 6
MIN_PASSAGE_TOKENS = 16  # less room than this for the best passage is not worth a model call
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
    variant: str = ""  # what about the gateway's admission can change the answer (cache scope)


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
    domains: tuple[str, ...] = ()  # of the passages, for the cache's permission check


@dataclass
class _Meter:
    """Tokens of one request: what the models reported, plus estimates where they report nothing."""

    estimated_prompt: int = 0
    input: int = 0
    output: int = 0
    reported: bool = False  # the answer call reported its own usage
    cut: bool = False  # the provider stopped at max_tokens

    def usage(self) -> Usage:
        return Usage(self.estimated_prompt, self.input, self.output)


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
    max_chars: int = sys.maxsize  # the response size limit
    truncated: bool = False
    pending: str = ""
    released: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    marker: bool = False
    blocked: GuardResult | None = None

    @property
    def stopped(self) -> bool:
        return self.marker or self.blocked is not None or self.truncated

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
        room = self.max_chars - sum(map(len, self.released))
        if len(segment) > room:
            segment, self.truncated = cut_text(segment, room).rstrip(), True
            if not segment:
                return []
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
        cache: AnswerCaching | None = None,
        max_prompt_tokens: int = 4000,
        max_answer_tokens: int = 1024,
    ) -> None:
        self._access = access
        self._cache = cache
        self._max_prompt, self._max_answer = max_prompt_tokens, max_answer_tokens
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
        limit = min(max_tokens, self._max_answer)

        def generate(prepared: _Prepared, meter: _Meter) -> Iterator[str]:
            completion = self._retry(
                lambda: llm.complete(
                    prepared.messages, system=prepared.template.system, max_tokens=limit
                )
            )
            meter.input += completion.input_tokens
            meter.output += completion.output_tokens
            meter.reported = True
            meter.cut = completion.stop_reason == "max_tokens"
            yield completion.text

        for event in self._answer(question, conversation_id, generate, who, limit):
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
        """Plan, then sources, then the answer sentence by sentence, then the final answer. A cache
        hit has no plan event: nothing was planned."""
        who = caller or Caller()
        llm = who.llm or self._llm
        limit = min(max_tokens, self._max_answer)

        def generate(prepared: _Prepared, meter: _Meter) -> Iterator[str]:
            meter.cut = (yield from self._stream(prepared, limit, llm)) == "max_tokens"

        return self._answer(question, conversation_id, generate, who, limit)

    def _answer(
        self,
        question: str,
        conversation_id: str | None,
        generate: Callable[[_Prepared, _Meter], Iterator[str]],
        who: Caller,
        max_tokens: int,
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
        history = self._conversations.history(conversation_id) if conversation_id else []
        history = history[-self._history_messages :]
        meter = _Meter()
        prepared: _Prepared | Answer
        scope = ""
        if clarification_needed(asked, history):
            plan = QueryPlan(asked, asked)
            prepared = Answer(CLARIFY, (), 0.0, False, plan, clarification=True)
        else:
            # Only a question with no history may use the cache: what a follow-up means, and so its
            # answer, depends on the conversation, which belongs to one user.
            if self._cache and not history:
                scope = self._scope(who, max_tokens)
                found = self._cache.lookup(scope, asked) if scope else None
                if found and self._may_read(who, found[0]):
                    yield from self._from_cache(*found, asked, answer_id, noted, conversation_id)
                    return
            prepared = self._prepare(asked, history, who, meter)
        if isinstance(prepared, Answer):
            answer = replace(
                prepared, id=answer_id, question=asked, findings=noted, usage=meter.usage()
            )
            yield from self._final(answer, conversation_id, None, llm)
            return
        yield from self._generate(
            prepared, generate, meter, asked, answer_id, noted, conversation_id, llm, max_tokens,
            scope,
        )  # fmt: skip

    def _generate(  # noqa: PLR0913, PLR0917 - one request, from its prompt to its record
        self,
        prepared: _Prepared,
        generate: Callable[[_Prepared, _Meter], Iterator[str]],
        meter: _Meter,
        asked: str,
        answer_id: str,
        noted: tuple[Finding, ...],
        conversation_id: str | None,
        llm: LLMProvider,
        max_tokens: int,
        scope: str,
    ) -> Iterator[AnswerEvent]:
        yield PlanEvent(prepared.plan)
        yield SourcesEvent(prepared.citations, prepared.confidence, grounded=True)
        sources = [c.parent_text or c.text for c in prepared.citations if c.cited]
        release = _Release(self._guard, sources, asked, max_chars=max_tokens * 4)
        produced = 0
        for chunk in generate(prepared, meter):
            produced += len(chunk)
            for segment in release.feed(chunk):
                yield TokenEvent(segment)
            if release.stopped:
                break
        for segment in release.finish():
            yield TokenEvent(segment)
        if not meter.reported:  # a stream reports nothing: estimated like the gateway bills it
            meter.input += meter.estimated_prompt
            meter.output += -(-produced // 4)
        findings = (*noted, *release.findings)
        base = Answer("", (), prepared.confidence, False, prepared.plan, id=answer_id,
                      question=asked, findings=findings, usage=meter.usage())  # fmt: skip
        if release.released:
            text = "".join(release.released)
            truncated = release.truncated or meter.cut
            answer = replace(base, text=text, citations=prepared.citations, grounded=True,
                             prompt=prepared.template.ref, truncated=truncated)  # fmt: skip
        elif release.blocked is not None:
            answer = replace(base, text=REFUSAL.format(reason=release.blocked.reason), blocked=True)
            yield TokenEvent(answer.text)
        else:  # the model said NO_EVIDENCE (or nothing)
            answer = replace(base, text=NO_EVIDENCE)
            yield TokenEvent(answer.text)
        if release.blocked is not None:
            self._record("output_blocked", answer_id, release.blocked.reason)
        # Only a grounded answer the guardrail let through whole is reused: "no evidence" or a
        # refusal would keep hiding content that may exist by the next request.
        if self._cache and scope and answer.grounded and release.blocked is None:
            self._cache.save(
                scope,
                asked,
                CachedAnswer(
                    answer_id=answer_id,
                    text=answer.text,
                    citations=answer.citations,
                    confidence=answer.confidence,
                    prompt=answer.prompt,
                    model=llm.model,
                    domains=prepared.domains,
                    findings=tuple(release.findings),
                    links=prepared.links,
                    truncated=answer.truncated,
                ),
            )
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

    # -- cache -----------------------------------------------------------------------------

    def _scope(self, who: Caller, max_tokens: int) -> str:
        """Everything that must be equal for two requests to share a cached answer: who may read
        what (roles and access policy), what was asked for (documents, length, model), and the
        versions of the corpus, catalog, prompts and guardrail policy. Empty: do not cache."""
        if not isinstance(self._index, Versioned):
            return ""
        try:
            corpus = self._index.version(self._collection)
        except Exception:
            log.warning("corpus version unavailable; not using the cache", exc_info=True)
            return ""
        if not corpus:
            return ""
        models = [  # another embedder or reranker retrieves differently (and embeds differently)
            (type(part).__name__, getattr(part, "model", ""))
            for part in (self._embedder, self._reranker)
        ]
        return fingerprint(
            [
                self._collection,
                corpus,
                None if who.roles is None else sorted(who.roles),
                self._access,
                sorted(set(who.documents)),
                who.variant or (who.llm or self._llm).model,
                max_tokens,
                self._prompts.get(ANSWER_PROMPT),
                self._prompts.get(PLANNER_PROMPT),
                self._guard.policy_version if self._guard else None,
                [self._candidates, self._top_k, self._min_relevance, self._max_context],
                [self._max_prompt, models],
            ]
        )

    def _may_read(self, who: Caller, entry: CachedAnswer) -> bool:
        """The scope already separates roles; checked again on the way out, so a wrong or tampered
        entry still cannot hand a document to someone who may not read it."""
        if self._access is None or who.roles is None:
            return True
        return all(self._access.allows_any(who.roles, domain) for domain in entry.domains)

    def _from_cache(  # noqa: PLR0913, PLR0917 - one hit, and the request it answers
        self,
        entry: CachedAnswer,
        hit: CacheHit,
        question: str,
        answer_id: str,
        noted: tuple[Finding, ...],
        conversation_id: str | None,
    ) -> Iterator[AnswerEvent]:
        """The stored text and passages under this request's own id and question: nothing of the
        earlier request (its wording, its plan, its conversation) is shown."""
        answer = Answer(
            entry.text, entry.citations, entry.confidence, True, QueryPlan(question, question),
            entry.prompt, id=answer_id, question=question, findings=(*noted, *entry.findings),
            cache=hit, truncated=entry.truncated,
        )  # fmt: skip
        yield SourcesEvent(entry.citations, entry.confidence, grounded=True)
        yield TokenEvent(entry.text)
        llm = self._llm
        yield DoneEvent(
            self._remember(conversation_id, question, answer, llm, entry.links, entry.answer_id)
        )

    # -- steps -----------------------------------------------------------------------------

    def _prepare(
        self, question: str, history: Sequence[Message], who: Caller, meter: _Meter
    ) -> _Prepared | Answer:
        template = self._prompts.get(ANSWER_PROMPT)
        fixed = prompt_tokens(
            template.system, [Message("user", template.render(context="", question=question))]
        )
        room = self._max_prompt - fixed  # for the passages and the history
        if room < MIN_PASSAGE_TOKENS:
            raise self._too_large(fixed)
        plan = self._plan(question, history, who.llm or self._llm, meter)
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
        # The best passage has first claim on the room, then recent history, then more passages.
        top = citations[0]
        head = estimate_tokens(f"[{top.number}] {top.doc_id}\n")
        if room < head + MIN_PASSAGE_TOKENS:
            raise self._too_large(fixed)
        need = min(head + estimate_tokens(top.parent_text or top.text), room)
        history = fit_history(history, room - need)
        room -= sum(estimate_tokens(m.content) for m in history)
        context = numbered_context(citations, min(self._max_context, room))
        citations = tuple(
            replace(c, cited=f"[{c.number}] {c.doc_id}\n" in context) for c in citations
        )
        prompt = template.render(context=context, question=question)
        messages = (*history, Message("user", prompt))
        meter.estimated_prompt = prompt_tokens(template.system, messages)
        log.info("prompt_used %s collection=%s", template.ref, self._collection)
        domains = tuple(sorted({h.metadata.get("domain", "") for h, _ in kept}))
        return _Prepared(plan, citations, citations[0].score, template, messages, links, domains)

    def _too_large(self, fixed: int) -> PromptTooLargeError:
        return PromptTooLargeError(
            f"the instructions and the question take {fixed} of the {self._max_prompt} tokens of"
            " the prompt limit, leaving no room for a passage"
        )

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

    def _plan(
        self, question: str, history: Sequence[Message], llm: LLMProvider, meter: _Meter
    ) -> QueryPlan:
        """Rewrite (standalone, with history), expand and decompose; degrade to the question. The
        planning prompt obeys the same limit: old turns go first, then the planning itself."""
        template = self._prompts.get(PLANNER_PROMPT)
        kept = list(history)
        while True:
            transcript = "\n".join(f"{m.role}: {m.content}" for m in kept) or "(none)"
            prompt = template.render(history=transcript, question=question)
            if prompt_tokens(template.system, [Message("user", prompt)]) <= self._max_prompt:
                break
            if not kept:
                return QueryPlan(question, question)
            kept = kept[2:]
        try:
            completion = self._retry(
                lambda: llm.complete(
                    [Message("user", prompt)], system=template.system, max_tokens=256
                )
            )
        except LLMError as error:
            log.warning("query planning failed, searching the question as is: %s", error)
            return QueryPlan(question, question)
        meter.input += completion.input_tokens
        meter.output += completion.output_tokens
        return parse_plan(question, completion.text)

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

    def _remember(  # noqa: PLR0913, PLR0917 - everything one answer's record needs
        self,
        conversation_id: str | None,
        question: str,
        answer: Answer,
        llm: LLMProvider,
        links: Sequence[LineageLink] = (),
        source: str = "",
    ) -> Answer:
        """Store the turn (masked) and the answer's audit record with its lineage."""
        if self._audit:
            detail = {
                "question": question,
                "prompt": answer.prompt,
                "model": answer.cache.model if answer.cache else llm.model,
                "usage": asdict(answer.usage),
                "policy": self._guard.policy_version if self._guard else "",
                "grounded": answer.grounded,
                "blocked": answer.blocked,
                "findings": [asdict(f) for f in answer.findings],
                "links": [asdict(link) for link in links if answer.grounded],
            }
            if answer.cache:  # no model ran: the request that paid for it is kept for the trail
                detail["cache"] = {**asdict(answer.cache), "source": source}
            elif isinstance(llm, Routed):  # the trail of the gateway's decisions for this request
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

    def _stream(
        self, prepared: _Prepared, max_tokens: int, llm: LLMProvider
    ) -> Generator[str, None, str | None]:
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
            if first is None:
                return None
            yield first
            return (yield from cast("Generator[str, None, str | None]", chunks))
        return None
