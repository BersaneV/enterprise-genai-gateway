"""Governance records: audit events and lineage (answer -> passage -> document -> version)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class AuditEvent:
    kind: str  # answer | input_blocked | output_blocked | document_quarantined | sql_query | ...
    subject: str  # answer id, document uri, retention run id
    reason: str = ""
    detail: Mapping[str, Any] = field(default_factory=dict)  # JSON-serialisable, PII already masked
    at: datetime | None = None  # set by the audit log when recorded


@dataclass(frozen=True)
class LineageLink:
    number: int  # [n] in the answer
    doc_id: str
    version: str
    content_hash: str  # of the document version
    chunk_hash: str  # of the passage (and its parent context) as indexed
    passage: str
