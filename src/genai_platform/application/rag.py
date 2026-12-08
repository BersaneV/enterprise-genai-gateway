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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace

from genai_platform.application.ports import (
    ConversationStore,
    Embedder,
    KeywordSearchable,
    LLMError,
    LLMProvider,
    LLMTimeoutError,
    PromptRegistry,
    Reranker,
    VectorIndex,
)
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
from genai_platform.domain.documents import SearchHit

ANSWER_PROMPT = "rag-answer"
PLANNER_PROMPT = "query-planner"
MAX_QUERIES = 6
log = logging.getLogger(__name__)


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
    ) -> None:
        self._llm, self._embedder, self._index = llm, embedder, index
        self._reranker, self._prompts, self._conversations = reranker, prompts, conversations
        self._collection, self._candidates, self._top_k = collection, candidates, top_k
        self._min_relevance, self._max_context = min_relevance, max_context_tokens
        self._history_messages = history_messages
        self._attempts, self._backoff, self._sleep = max_attempts, backoff_seconds, sleep

    @property
    def model(self) -> str:
        return self._llm.model

    def execute(
        self, question: str, conversation_id: str | None = None, max_tokens: int = 512
    ) -> Answer:
        """Synchronous answer (one model call for the plan, one for the answer)."""
        prepared = self._prepare(question, conversation_id)
        if isinstance(prepared, Answer):
            return self._remember(conversation_id, question, prepared)
        completion = self._retry(
            lambda: self._llm.complete(
                prepared.messages, system=prepared.template.system, max_tokens=max_tokens
            )
        )
        return self._remember(conversation_id, question, self._finish(prepared, completion.text))

    def stream(
        self, question: str, conversation_id: str | None = None, max_tokens: int = 512
    ) -> Iterator[AnswerEvent]:
        """Plan, then sources, then the answer token by token, then the final answer."""
        prepared = self._prepare(question, conversation_id)
        if isinstance(prepared, Answer):
            yield PlanEvent(prepared.plan)
            yield SourcesEvent((), prepared.confidence, grounded=False)
            yield TokenEvent(prepared.text)
            yield DoneEvent(self._remember(conversation_id, question, prepared))
            return
        yield PlanEvent(prepared.plan)
        yield SourcesEvent(prepared.citations, prepared.confidence, grounded=True)
        parts: list[str] = []
        held: list[str] = []  # chunks that may still spell the NO_EVIDENCE marker
        for chunk in self._stream(prepared, max_tokens):
            parts.append(chunk)
            text = "".join(parts).lstrip()
            if NO_EVIDENCE_MARKER.startswith(text) or text.startswith(NO_EVIDENCE_MARKER):
                held.append(chunk)
                continue
            for pending in (*held, chunk):
                yield TokenEvent(pending)
            held.clear()
        answer = self._finish(prepared, "".join(parts))
        if held:  # the reply was the marker (or only whitespace): stream the final text instead
            yield TokenEvent(answer.text if not answer.grounded else "".join(held))
        yield DoneEvent(self._remember(conversation_id, question, answer))

    # -- steps -----------------------------------------------------------------------------

    def _prepare(self, question: str, conversation_id: str | None) -> _Prepared | Answer:
        history = self._conversations.history(conversation_id) if conversation_id else []
        history = history[-self._history_messages :]
        if clarification_needed(question, history):
            plan = QueryPlan(question, question)
            return Answer(CLARIFY, (), 0.0, False, plan, clarification=True)
        plan = self._plan(question, history)
        hits = self._retrieve(plan)
        # Rerank against the user's words; the rewrite is only needed to resolve a follow-up.
        # (Measured: reranking on the rewrite dropped a correct passage from 0.99 to 0.01.)
        target = plan.rewritten if history else question
        ranked = self._reranker.rerank(target, [h.text for h in hits], self._top_k)
        kept = [(hits[i], score) for i, score in ranked if score >= self._min_relevance]
        if not kept:
            best = max((score for _, score in ranked), default=0.0)
            return Answer(NO_EVIDENCE, (), round(best, 3), False, plan)
        citations = tuple(
            Citation(n, h.doc_id, h.text, h.parent_text, round(score, 3), h.metadata)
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
        return _Prepared(plan, citations, citations[0].score, template, messages)

    def _plan(self, question: str, history: Sequence[Message]) -> QueryPlan:
        """Rewrite (standalone, with history), expand and decompose; degrade to the question."""
        template = self._prompts.get(PLANNER_PROMPT)
        transcript = "\n".join(f"{m.role}: {m.content}" for m in history) or "(none)"
        prompt = template.render(history=transcript, question=question)
        try:
            raw = self._retry(
                lambda: self._llm.complete(
                    [Message("user", prompt)], system=template.system, max_tokens=256
                )
            ).text
        except LLMError as error:
            log.warning("query planning failed, searching the question as is: %s", error)
            return QueryPlan(question, question)
        return parse_plan(question, raw)

    def _retrieve(self, plan: QueryPlan) -> list[SearchHit]:
        """Vector and keyword rankings for every planned query, fused with RRF."""
        queries = plan.queries[:MAX_QUERIES]
        found: dict[tuple[str, str], SearchHit] = {}
        rankings: list[list[tuple[str, str]]] = []
        for query, vector in zip(queries, self._embedder.embed(queries), strict=True):
            n = self._candidates
            results = [self._index.search(self._collection, vector, n)]
            if isinstance(self._index, KeywordSearchable):
                results.append(self._index.keyword_search(self._collection, query, n))
            for hits in results:
                rankings.append([(h.doc_id, h.text) for h in hits])
                for h in hits:
                    found.setdefault((h.doc_id, h.text), h)
        fused = reciprocal_rank_fusion(rankings)[: self._candidates]
        return [found[key] for key, _ in fused]

    def _finish(self, prepared: _Prepared, text: str) -> Answer:
        if NO_EVIDENCE_MARKER in text:
            return Answer(NO_EVIDENCE, (), prepared.confidence, False, prepared.plan)
        return Answer(
            text.strip(),
            prepared.citations,
            prepared.confidence,
            True,
            prepared.plan,
            prepared.template.ref,
        )

    def _remember(self, conversation_id: str | None, question: str, answer: Answer) -> Answer:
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

    def _stream(self, prepared: _Prepared, max_tokens: int) -> Iterator[str]:
        """Stream the answer; a timeout before the first token is retried like any call."""
        for attempt in range(1, self._attempts + 1):
            chunks = self._llm.stream(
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
