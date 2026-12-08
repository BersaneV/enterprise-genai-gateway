"""Retrieval evaluation against a golden set: hit rate and mean reciprocal rank at k."""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from genai_platform.application.ingestion import Chunker, IngestDocument
from genai_platform.application.ports import (
    DocumentStore,
    Embedder,
    EntityExtractor,
    Parser,
    VectorIndex,
)
from genai_platform.domain.documents import (
    InvalidDocumentError,
    SourceDocument,
    UnsupportedFormatError,
)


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


@dataclass(frozen=True)
class EmbedderTrial:
    name: str
    dimensions: int
    report: RetrievalReport
    ingest_seconds: float
    query_ms: float  # mean embed + search time per golden query
    baseline: bool = False  # reported for reference, never chosen


class CompareEmbedders:
    """Index the corpus with each candidate embedder (fresh index each); score the golden set."""

    def __init__(
        self,
        *,
        stores: Sequence[DocumentStore],
        parser: Parser,
        extractor: EntityExtractor,
        chunker: Chunker,
        new_index: Callable[[], VectorIndex],
    ) -> None:
        self._stores, self._parser, self._extractor = stores, parser, extractor
        self._chunker, self._new_index = chunker, new_index

    def execute(
        self,
        candidates: Mapping[str, Embedder],
        cases: Sequence[GoldenCase],
        k: int = 5,
        baselines: Mapping[str, Embedder] | None = None,
    ) -> list[EmbedderTrial]:
        docs = [store.get(uri) for store in self._stores for uri in store.list_uris()]
        parsed = _Preparsed(self._parser, docs)  # parse once, so timings measure embedding only
        baselines = baselines or {}
        trials = []
        for name, embedder in {**candidates, **baselines}.items():
            index = self._new_index()
            ingest = IngestDocument(
                parser=parsed,
                extractor=self._extractor,
                embedder=embedder,
                index=index,
                chunker=self._chunker,
                collection="compare",
            )
            started = time.perf_counter()
            for doc in docs:
                with contextlib.suppress(UnsupportedFormatError, InvalidDocumentError):
                    ingest.execute(doc)
            indexed = time.perf_counter()
            report = EvaluateRetrieval(
                embedder=embedder, index=index, collection="compare"
            ).execute(cases, k)
            query_ms = (time.perf_counter() - indexed) * 1000 / max(len(cases), 1)
            trials.append(
                EmbedderTrial(
                    name,
                    embedder.dimensions,
                    report,
                    indexed - started,
                    query_ms,
                    baseline=name in baselines,
                )
            )
        return trials


class _Preparsed:
    def __init__(self, parser: Parser, docs: Sequence[SourceDocument]) -> None:
        self._texts: dict[str, str | UnsupportedFormatError] = {}
        for doc in docs:
            try:
                self._texts[doc.content_hash] = parser.parse(doc)
            except UnsupportedFormatError as error:
                self._texts[doc.content_hash] = error

    def parse(self, doc: SourceDocument) -> str:
        text = self._texts[doc.content_hash]
        if isinstance(text, UnsupportedFormatError):
            raise text
        return text


def choose_embedder(trials: Sequence[EmbedderTrial]) -> EmbedderTrial:
    """Among the non-baseline candidates: best hit rate, then best MRR, then the faster one."""
    eligible = [t for t in trials if not t.baseline]
    return max(eligible, key=lambda t: (t.report.hit_rate, t.report.mrr, -t.query_ms))
