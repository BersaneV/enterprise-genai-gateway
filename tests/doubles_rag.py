"""Deterministic doubles of the RAG ports (part of the slice 2 oracle)."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

from genai_platform.application.ports import Completion, LLMError, LLMTimeoutError
from genai_platform.domain.answers import Message

STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "our",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "which",
        "who",
        "with",
        "must",
        "should",
    ]
)


def _terms(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOPWORDS}


class ScriptedLLM:
    """Always replies with the same text; can time out or fail a given number of times."""

    model = "scripted"

    def __init__(
        self, reply: str = "Grounded answer [1].", *, timeouts: int = 0, error: bool = False
    ) -> None:
        self.reply, self.timeouts, self.error = reply, timeouts, error
        self.calls: list[dict[str, Any]] = []

    def _call(self, messages: Sequence[Message], system: str, max_tokens: int) -> None:
        self.calls.append({"system": system, "messages": list(messages), "max_tokens": max_tokens})
        if self.timeouts > 0:
            self.timeouts -= 1
            raise LLMTimeoutError("scripted timeout")
        if self.error:
            raise LLMError("scripted failure")

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion:
        self._call(messages, system, max_tokens)
        used = sum(len(m.content.split()) for m in messages)
        return Completion(self.reply, used, len(self.reply.split()), "end_turn")

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Iterator[str]:
        self._call(messages, system, max_tokens)
        yield from re.findall(r"\S+\s*", self.reply)


class OverlapReranker:
    """Score = share of the query's content words found in the passage, in [0, 1]."""

    def rerank(self, query: str, passages: Sequence[str], top_k: int) -> list[tuple[int, float]]:
        wanted = _terms(query) or {query.lower()}
        scored = [(i, len(wanted & _terms(p)) / len(wanted)) for i, p in enumerate(passages)]
        scored.sort(key=lambda pair: (-pair[1], pair[0]))
        return scored[:top_k]
