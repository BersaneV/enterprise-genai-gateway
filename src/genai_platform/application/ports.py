"""Ports of the ingestion use cases; adapters live in infrastructure/local and /aws."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from genai_platform.domain.documents import Chunk, Entity, SearchHit, SourceDocument


class DocumentStore(Protocol):
    """A source of documents. URIs start with f"{name}/": a sync only touches its own documents."""

    name: str

    def list_uris(self) -> list[str]: ...

    def get(self, uri: str) -> SourceDocument:
        """Raise KeyError when the document does not exist."""
        ...


class Parser(Protocol):
    def parse(self, doc: SourceDocument) -> str:
        """Return the document as Markdown text; raise UnsupportedFormatError if it cannot."""
        ...


class EntityExtractor(Protocol):
    def extract(self, text: str) -> list[Entity]: ...


class Embedder(Protocol):
    dimensions: int

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class VectorIndex(Protocol):
    def upsert(self, collection: str, chunks: Sequence[Chunk]) -> None: ...

    def chunk_hashes(self, collection: str, doc_id: str) -> set[str]: ...

    def doc_ids(self, collection: str) -> set[str]: ...

    def delete(
        self, collection: str, doc_id: str, chunk_hashes: Collection[str] | None = None
    ) -> int:
        """Delete the given chunks of a document (all of them when None); return how many."""
        ...

    def search(self, collection: str, vector: Sequence[float], k: int) -> list[SearchHit]: ...


@runtime_checkable
class MetadataUpdatable(Protocol):
    """Optional VectorIndex capability: rewrite stored chunk metadata without re-embedding."""

    def update_metadata(self, collection: str, chunks: Sequence[Chunk]) -> int:
        """Update metadata and ordinal of the chunks that exist; return how many changed."""
        ...


@dataclass(frozen=True)
class Job:
    id: str
    payload: Mapping[str, str]
    attempts: int


class JobQueue(Protocol):
    def enqueue(self, payload: Mapping[str, str]) -> str: ...

    def claim(self) -> Job | None:
        """Hand out one job; it stays invisible to other workers until completed or failed."""
        ...

    def complete(self, job: Job) -> None: ...

    def fail(self, job: Job) -> None:
        """Release the job so it can be retried."""
        ...
