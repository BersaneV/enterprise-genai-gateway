"""Retrieval evaluation against a golden set: hit rate and mean reciprocal rank at k."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from genai_platform.application.ports import Embedder, VectorIndex


@dataclass(frozen=True)
class GoldenCase:
    query: str
    uri: str
    expected: str


@dataclass(frozen=True)
class CaseResult:
    case: GoldenCase
    rank: int | None  # 1-based position of the first hit, None when missing from the top k


@dataclass(frozen=True)
class RetrievalReport:
    k: int
    results: tuple[CaseResult, ...]

    @property
    def hit_rate(self) -> float:
        return sum(r.rank is not None for r in self.results) / max(len(self.results), 1)

    @property
    def mrr(self) -> float:
        return sum(1 / r.rank for r in self.results if r.rank) / max(len(self.results), 1)


class EvaluateRetrieval:
    def __init__(self, *, embedder: Embedder, index: VectorIndex, collection: str) -> None:
        self._embedder, self._index, self._collection = embedder, index, collection

    def execute(self, cases: Sequence[GoldenCase], k: int = 5) -> RetrievalReport:
        vectors = self._embedder.embed([c.query for c in cases])
        results = []
        for case, vector in zip(cases, vectors, strict=True):
            hits = self._index.search(self._collection, vector, k)
            ranks = [
                i for i, h in enumerate(hits, 1) if h.doc_id == case.uri and case.expected in h.text
            ]
            results.append(CaseResult(case, ranks[0] if ranks else None))
        return RetrievalReport(k, tuple(results))
