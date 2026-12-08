"""Ingestion use cases: validate, extract, enrich, chunk, embed and upsert by content hash."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from genai_platform.application.ports import (
    DocumentStore,
    EntityExtractor,
    Job,
    JobQueue,
    Parser,
    VectorIndex,
)
from genai_platform.application.ports import Embedder as EmbedderPort
from genai_platform.domain.chunking import TextSpan
from genai_platform.domain.documents import (
    Chunk,
    Entity,
    InvalidDocumentError,
    SourceDocument,
    UnsupportedFormatError,
    chunk_hash,
)
from genai_platform.domain.quality import QualityReport, assess, normalize

Chunker = Callable[[str], Sequence[TextSpan]]
MAX_ATTEMPTS = 3


@dataclass(frozen=True)
class IngestReport:
    doc_id: str
    media_type: str
    chunks: int
    embedded: int
    deleted: int
    entities: int
    quality: QualityReport


def _leaves(spans: Sequence[TextSpan]) -> list[tuple[str, str | None]]:
    """(text, parent_text) of every span that is not a parent; duplicates collapse to one."""
    parents = {s.parent for s in spans if s.parent is not None}
    leaves = [
        (s.text, spans[s.parent].text if s.parent is not None else None)
        for i, s in enumerate(spans)
        if i not in parents
    ]
    return list(dict.fromkeys(leaves))


def _metadata(doc: SourceDocument, entities: Sequence[Entity], text: str) -> dict[str, str]:
    found = sorted({f"{e.kind}:{e.text}" for e in entities if e.text in text})
    return {
        **doc.metadata.extra,
        "author": doc.metadata.author,
        "domain": doc.metadata.domain,
        "version": doc.metadata.version,
        "media_type": doc.media_type,
        "content_hash": doc.content_hash,
        "entities": "; ".join(found[:20]),
    }


class IngestDocument:
    def __init__(  # noqa: PLR0913 - one argument per port, keyword-only
        self,
        *,
        parser: Parser,
        extractor: EntityExtractor,
        embedder: EmbedderPort,
        index: VectorIndex,
        chunker: Chunker,
        collection: str,
        batch_size: int = 32,
    ) -> None:
        self._parser, self._extractor, self._embedder = parser, extractor, embedder
        self._index, self._chunker, self._collection = index, chunker, collection
        self._batch_size = batch_size

    def execute(self, doc: SourceDocument) -> IngestReport:
        text = normalize(self._parser.parse(doc))
        quality = assess(doc, text)
        entities = self._extractor.extract(text)
        # shortcut: the hash covers text only, so a metadata-only change is not re-indexed;
        # re-ingest with a new collection or add metadata to the hash if that matters.
        chunks = [
            Chunk(doc.uri, chunk_hash(t, p), i, t, p, _metadata(doc, entities, t))
            for i, (t, p) in enumerate(_leaves(self._chunker(text)))
        ]
        existing = self._index.chunk_hashes(self._collection, doc.uri)
        new = [c for c in chunks if c.chunk_hash not in existing]
        for start in range(0, len(new), self._batch_size):
            batch = new[start : start + self._batch_size]
            vectors = self._embedder.embed([c.text for c in batch])
            self._index.upsert(
                self._collection,
                [replace(c, vector=tuple(v)) for c, v in zip(batch, vectors, strict=True)],
            )
        stale = existing - {c.chunk_hash for c in chunks}
        deleted = self._index.delete(self._collection, doc.uri, stale) if stale else 0
        return IngestReport(
            doc.uri, doc.media_type, len(chunks), len(new), deleted, len(entities), quality
        )


@dataclass
class SyncReport:
    ingested: list[IngestReport] = field(default_factory=list)
    queued: int = 0
    failed: dict[str, str] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)


class SyncCorpus:
    """Bring the index in line with a store: (re)ingest its documents, drop the ones it lost.

    With a queue, documents are enqueued for IngestWorker instead of ingested inline.
    """

    def __init__(
        self,
        *,
        store: DocumentStore,
        ingest: IngestDocument,
        index: VectorIndex,
        collection: str,
        queue: JobQueue | None = None,
    ) -> None:
        self._store, self._ingest, self._index = store, ingest, index
        self._collection, self._queue = collection, queue

    def execute(self) -> SyncReport:
        report = SyncReport()
        uris = self._store.list_uris()
        for uri in uris:
            if self._queue:
                self._queue.enqueue({"store": self._store.name, "uri": uri})
                report.queued += 1
                continue
            try:
                report.ingested.append(self._ingest.execute(self._store.get(uri)))
            except (UnsupportedFormatError, InvalidDocumentError) as error:
                report.failed[uri] = str(error)
        prefix = f"{self._store.name}/"
        known = set(uris)
        report.removed = sorted(
            d
            for d in self._index.doc_ids(self._collection)
            if d.startswith(prefix) and d not in known
        )
        for doc_id in report.removed:
            self._index.delete(self._collection, doc_id)
        return report


class IngestWorker:
    """Drains the queue; a job that keeps failing is dropped after MAX_ATTEMPTS and reported."""

    def __init__(
        self, *, queue: JobQueue, stores: Mapping[str, DocumentStore], ingest: IngestDocument
    ) -> None:
        self._queue, self._stores, self._ingest = queue, stores, ingest

    def run(self) -> SyncReport:
        report = SyncReport()
        while (job := self._queue.claim()) is not None:
            self._handle(job, report)
        return report

    def _handle(self, job: Job, report: SyncReport) -> None:
        uri = job.payload["uri"]
        try:
            report.ingested.append(
                self._ingest.execute(self._stores[job.payload["store"]].get(uri))
            )
        except (UnsupportedFormatError, InvalidDocumentError, KeyError) as error:
            report.failed[uri] = str(error)  # permanent: retrying cannot fix it
        except Exception as error:
            if job.attempts < MAX_ATTEMPTS:
                self._queue.fail(job)
                return
            report.failed[uri] = f"gave up after {job.attempts} attempts: {error}"
        self._queue.complete(job)
