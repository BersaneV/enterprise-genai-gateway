"""Answers grounded in retrieved passages: messages, citations, query plans, prompt templates,
reciprocal rank fusion, confidence and the clarification rule. Pure functions, no IO."""

from __future__ import annotations

import math
import re
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from genai_platform.domain.guardrails import Finding

NO_EVIDENCE = "No evidence found in the indexed documents to answer this question."
NO_EVIDENCE_MARKER = "NO_EVIDENCE"  # what the answer prompt tells the model to reply with
CLARIFY = (
    "Could you give more detail? Name the policy, control or system you are asking about"
    " (for example: AC-7 lockout, data retention, incident severity)?"
)

_STOPWORDS = frozenset(
    (  # noqa: SIM905 - a word list reads better as one string
        "a about an and any are as at be by can could do does for from has have how i in is it its"
        " me my of on or our so tell that the their them there these they this those to was we"
        " what when where which who why will with you your"
    ).split()
)
_MIN_CONTENT_WORDS = 2
_SHORT_QUESTION_WORDS = 4
_ANAPHORA = frozenset({"it", "that", "this", "those", "these", "they", "them", "there"})


@dataclass(frozen=True)
class Message:
    role: str  # "user" or "assistant"
    content: str
    prompt: str | None = None  # template name@version that produced an assistant message (audit)


@dataclass(frozen=True)
class Citation:
    number: int  # [n] in the answer, 1-based
    doc_id: str
    text: str  # the retrieved passage itself, never model output
    parent_text: str | None
    score: float  # rerank relevance in [0, 1]
    metadata: Mapping[str, str]
    cited: bool = False  # sent to the model as context (it fit in the token budget)


@dataclass(frozen=True)
class QueryPlan:
    original: str
    rewritten: str
    expansions: tuple[str, ...] = ()
    sub_questions: tuple[str, ...] = ()

    @property
    def queries(self) -> list[str]:
        """Every query to search, the user's own words first, without duplicates."""
        seen: dict[str, None] = {}
        for q in (self.original, self.rewritten, *self.expansions, *self.sub_questions):
            if q.strip():
                seen.setdefault(q.strip(), None)
        return list(seen)


class PromptTooLargeError(ValueError):
    """The instructions and the question alone do not fit in the configured prompt limit."""


@dataclass(frozen=True)
class Usage:
    """Tokens of one request. All zero when no language model was called (a cache hit)."""

    estimated_prompt_tokens: int = 0  # of the answer prompt, before the call
    input_tokens: int = 0  # every model call of the request: reported, or estimated for a stream
    output_tokens: int = 0


@dataclass(frozen=True)
class CacheHit:
    kind: str  # "exact" or "semantic"
    similarity: float  # cosine; 1.0 for the same question
    model: str  # the model that wrote the answer, for an earlier request


@dataclass(frozen=True)
class Answer:
    text: str
    citations: tuple[Citation, ...]
    confidence: float
    grounded: bool
    plan: QueryPlan
    prompt: str = ""
    clarification: bool = False
    id: str = ""  # audit and lineage key
    question: str = ""  # the question as sent to the model (PII masked)
    blocked: bool = False  # stopped by a guardrail; `text` says why
    findings: tuple[Finding, ...] = ()
    usage: Usage = Usage()
    cache: CacheHit | None = None  # set when the answer was served from the cache
    truncated: bool = False  # cut at the response size limit


@dataclass(frozen=True)
class PromptTemplate:
    """A governed prompt: a versioned system role and user template with its approval."""

    name: str
    version: str
    system: str
    template: str
    approved_by: str = ""
    variables: tuple[str, ...] = field(default=())

    @property
    def ref(self) -> str:
        return f"{self.name}@{self.version}"

    def render(self, **values: str) -> str:
        missing = set(self.variables) - values.keys()
        if missing:
            raise KeyError(f"{self.ref}: missing variables {sorted(missing)}")
        return self.template.format_map(values)


def content_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in _STOPWORDS]


def clarification_needed(question: str, history: Sequence[Message]) -> bool:
    """Too vague to search: under two content words, or a pronoun with nothing to refer to."""
    if history:
        return False
    words = re.findall(r"[a-z0-9]+", question.lower())
    dangling = bool(_ANAPHORA & set(words)) and len(words) <= _SHORT_QUESTION_WORDS
    return len(content_words(question)) < _MIN_CONTENT_WORDS or dangling


def reciprocal_rank_fusion[K: Hashable](
    rankings: Sequence[Sequence[K]], k: int = 60
) -> list[tuple[K, float]]:
    """RRF: score(d) = sum over rankings of 1 / (k + rank). Ties keep first-seen order."""
    scores: dict[K, float] = {}
    for ranking in rankings:
        for rank, key in enumerate(ranking, 1):
            scores[key] = scores.get(key, 0.0) + 1 / (k + rank)
    return sorted(scores.items(), key=lambda pair: -pair[1])


def sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-max(min(x, 50.0), -50.0)))


def confidence_label(confidence: float) -> str:
    return "high" if confidence >= 0.7 else "medium" if confidence >= 0.4 else "low"  # noqa: PLR2004


def estimate_tokens(text: str) -> int:
    """Rough token count (about 4 characters per token in English); good enough for budgets."""
    return math.ceil(len(text) / 4)


def prompt_tokens(system: str, messages: Sequence[Message]) -> int:
    """Estimate of what one model call sends."""
    return estimate_tokens(system) + sum(estimate_tokens(m.content) for m in messages)


def fit_history(history: Sequence[Message], budget: int) -> list[Message]:
    """Drop the oldest turns (question and reply) until the rest fits the budget."""
    kept = list(history)
    while kept and sum(estimate_tokens(m.content) for m in kept) > budget:
        kept = kept[2:]
    return kept


def cut_text(text: str, max_chars: int) -> str:
    """`text` within `max_chars`, cut at a word boundary when there is one."""
    if len(text) <= max_chars:
        return text
    head = text[:max_chars]
    words = head.rsplit(None, 1)
    return words[0] if len(words) > 1 else head


def numbered_context(citations: Sequence[Citation], max_tokens: int) -> str:
    """[n] source + passage (with its parent context when there is one), within a token budget.

    Lower-ranked passages are dropped first. The best one is always sent: without its wide context
    when that does not fit, and cut short when even the passage itself does not.
    """
    blocks: list[str] = []
    parents: set[str] = set()
    used = 0
    for c in citations:
        # Sibling leaves share a parent: send the wide context once, then only the leaf.
        wide = c.parent_text if c.parent_text and c.parent_text not in parents else None
        parents.add(c.parent_text or "")
        head = ("\n\n" if blocks else "") + f"[{c.number}] {c.doc_id}\n"
        block = head + (wide or c.text)
        if used + estimate_tokens(block) > max_tokens:
            if not blocks:  # the best passage fills the budget by itself
                blocks.append(cut_text(head + c.text, max_tokens * 4))
            break
        blocks.append(block)
        used += estimate_tokens(block)
    return "".join(blocks)
