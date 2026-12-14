"""AnswerCache on Postgres + pgvector. Lookups are always inside one scope, so the few entries of a
scope are compared exactly (no HNSW index, and embeddings of any dimension)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict
from datetime import datetime
from typing import Any

from genai_platform.domain.answers import Citation
from genai_platform.domain.cache import CachedAnswer
from genai_platform.domain.governance import LineageLink
from genai_platform.domain.guardrails import Finding
from genai_platform.infrastructure.local.postgres import ConnectionPool


def _entry(data: dict[str, Any]) -> CachedAnswer:
    return CachedAnswer(
        **{
            **data,
            "citations": tuple(Citation(**c) for c in data["citations"]),
            "findings": tuple(Finding(**f) for f in data["findings"]),
            "links": tuple(LineageLink(**link) for link in data["links"]),
            "domains": tuple(data["domains"]),
            "terms": tuple(data["terms"]),
        }
    )


def _literal(vector: Sequence[float] | None) -> str | None:
    return None if vector is None else "[" + ",".join(repr(float(v)) for v in vector) + "]"


class PostgresAnswerCache:
    def __init__(self, database_url: str) -> None:
        self._pool = ConnectionPool(database_url)

    def get(self, scope: str, key: str) -> CachedAnswer | None:
        with self._pool.connection() as db:
            rows = db.run(
                "SELECT entry FROM answer_cache WHERE scope = :s AND key = :k", s=scope, k=key
            )
        return _entry(rows[0][0]) if rows else None

    def nearest(self, scope: str, vector: Sequence[float]) -> tuple[CachedAnswer, float] | None:
        with self._pool.connection() as db:
            rows = db.run(
                "SELECT entry, 1 - (embedding <=> CAST(:v AS vector)) FROM answer_cache"
                " WHERE scope = :s AND embedding IS NOT NULL"
                " ORDER BY embedding <=> CAST(:v AS vector) LIMIT 1",
                v=_literal(vector),
                s=scope,
            )
        return (_entry(rows[0][0]), float(rows[0][1])) if rows else None

    def put(
        self, scope: str, key: str, vector: Sequence[float] | None, entry: CachedAnswer
    ) -> None:
        with self._pool.connection() as db:
            db.run(
                "INSERT INTO answer_cache (scope, key, embedding, entry) VALUES"
                " (:s, :k, CAST(:v AS vector), CAST(:e AS jsonb))"
                " ON CONFLICT (scope, key) DO UPDATE SET embedding = EXCLUDED.embedding,"
                " entry = EXCLUDED.entry, created_at = now()",
                s=scope,
                k=key,
                v=_literal(vector),
                e=json.dumps(asdict(entry)),
            )

    def purge(self, before: datetime) -> int:
        """Retention: delete entries written before the instant."""
        with self._pool.connection() as db:
            db.run("DELETE FROM answer_cache WHERE created_at < :t", t=before)
            return int(db.row_count)
