"""Hybrid retrieval needs both halves: a rare identifier only keyword search finds, a paraphrase
only vector search finds. Each case also runs with one half removed and must then miss."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from doubles_rag import ScriptedLLM

from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.documents import Chunk, SearchHit, chunk_hash
from genai_platform.infrastructure.local.memory import (
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry

ROOT = Path(__file__).resolve().parents[1]
RARE = "XQ-17 signing keys are rotated every 90 days."
SCREENS = "Staff must lock their screens when leaving their desks."
PASSAGES = {
    SCREENS: (1.0, 0.0, 0.0, 0.0),
    RARE: (0.0, 0.0, 0.0, 1.0),
    "Backup snapshots are kept for 35 days in the vault.": (0.0, 1.0, 0.0, 0.0),
    "Visitors sign the lobby register on arrival.": (0.0, 0.9, 0.1, 0.0),
}
QUERIES = {
    # shares the rare tokens with RARE, but its embedding points at the distractors
    "How often is XQ-17 rotated?": (0.0, 1.0, 0.2, 0.0),
    # no word in common with SCREENS, but its embedding points straight at it
    "What should employees do with computers before walking away?": (1.0, 0.0, 0.0, 0.0),
}


class _Embedder:
    dimensions = 4

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [list(QUERIES[t]) for t in texts]


class _KeepOrder:
    """Reranker that trusts the fused order, so the test isolates retrieval."""

    def rerank(self, query: str, passages: Sequence[str], top_k: int) -> list[tuple[int, float]]:
        return [(i, 1.0) for i in range(min(top_k, len(passages)))]


class _VectorOnly:
    def __init__(self, inner: InMemoryVectorIndex) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> object:
        if name == "keyword_search":
            raise AttributeError(name)
        return getattr(self._inner, name)


class _KeywordOnly(_VectorOnly):
    def __getattr__(self, name: str) -> object:
        return getattr(self._inner, name)

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]:
        return []

    def keyword_search(self, collection: str, query: str, k: int) -> list[SearchHit]:
        return self._inner.keyword_search(collection, query, k)


def _index() -> InMemoryVectorIndex:
    index = InMemoryVectorIndex()
    index.upsert(
        "h",
        [
            Chunk("doc.md", chunk_hash(t, None), i, t, None, {}, v)
            for i, (t, v) in enumerate(PASSAGES.items())
        ],
    )
    return index


def _cited(index: object, question: str) -> list[str]:
    answers = AnswerQuestion(
        llm=ScriptedLLM(),
        embedder=_Embedder(),
        index=index,  # type: ignore[arg-type]
        reranker=_KeepOrder(),
        prompts=YamlPromptRegistry(ROOT / "prompts"),
        conversations=InMemoryConversationStore(),
        collection="h",
        candidates=2,  # each half contributes its top 2: a passage must earn its place
        top_k=2,
    )
    return [c.text for c in answers.execute(question).citations]


@pytest.mark.parametrize(
    ("question", "expected", "ablated"),
    [
        ("How often is XQ-17 rotated?", RARE, _VectorOnly),
        ("What should employees do with computers before walking away?", SCREENS, _KeywordOnly),
    ],
    ids=["rare-identifier-needs-keyword", "paraphrase-needs-vector"],
)
def test_fusion_needs_both_halves(question: str, expected: str, ablated: type) -> None:
    index = _index()
    assert expected in _cited(index, question)
    assert expected not in _cited(ablated(index), question)
