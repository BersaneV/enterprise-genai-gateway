"""Documents, chunks and search hits of the ingestion pipeline."""

from __future__ import annotations

import hashlib
import mimetypes
from collections.abc import Mapping
from dataclasses import dataclass, field


class UnsupportedFormatError(ValueError):
    """No parser can turn this document into text."""


class InvalidDocumentError(ValueError):
    """The document failed a data-quality rule and must not be indexed."""


@dataclass(frozen=True)
class DocumentMetadata:
    author: str
    domain: str
    version: str
    extra: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceDocument:
    uri: str
    data: bytes
    metadata: DocumentMetadata

    @property
    def content_hash(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def media_type(self) -> str:
        return mimetypes.guess_type(self.uri)[0] or "application/octet-stream"


@dataclass(frozen=True)
class Entity:
    kind: str
    text: str


@dataclass(frozen=True)
class Chunk:
    """A leaf passage stored in the vector index; `parent_text` is its wider context, if any."""

    doc_id: str
    chunk_hash: str
    ordinal: int
    text: str
    parent_text: str | None
    metadata: Mapping[str, str]
    vector: tuple[float, ...] = ()


@dataclass(frozen=True)
class SearchHit:
    doc_id: str
    text: str
    parent_text: str | None
    score: float
    metadata: Mapping[str, str]


def chunk_hash(text: str, parent_text: str | None) -> str:
    return hashlib.sha256(f"{parent_text or ''}\x00{text}".encode()).hexdigest()
