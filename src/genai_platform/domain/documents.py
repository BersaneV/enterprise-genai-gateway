"""Documents, chunks and search hits of the ingestion pipeline."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field

# Static map instead of `mimetypes`, which reads the host's mime.types files (IO, varies by OS).
MEDIA_TYPES = {
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".csv": "text/csv",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


def media_type(uri: str) -> str:
    name = uri.rsplit("/", 1)[-1].lower()
    suffix = name[name.rfind(".") :] if "." in name else ""
    return MEDIA_TYPES.get(suffix, "application/octet-stream")


class UnsupportedFormatError(ValueError):
    """No parser can turn this document into text."""


class InvalidDocumentError(ValueError):
    """The document failed a data-quality rule and must not be indexed."""


class QuarantinedDocumentError(InvalidDocumentError):
    """The document carries instructions aimed at the model (indirect prompt injection)."""

    def __init__(self, uri: str, reason: str) -> None:
        super().__init__(f"{uri} quarantined: {reason}")
        self.uri, self.reason = uri, reason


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
        return media_type(self.uri)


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
