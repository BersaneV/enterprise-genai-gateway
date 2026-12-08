"""AuditLog on Postgres: append-only rows (kind, subject, reason, JSON detail, time)."""

from __future__ import annotations

import json
from datetime import datetime

from genai_platform.domain.governance import AuditEvent
from genai_platform.infrastructure.local.postgres import ConnectionPool


class PostgresAuditLog:
    def __init__(self, database_url: str) -> None:
        self._pool = ConnectionPool(database_url)

    def record(self, event: AuditEvent) -> None:
        with self._pool.connection() as db:
            db.run(
                "INSERT INTO audit_events (kind, subject, reason, detail, at)"
                " VALUES (:k, :s, :r, CAST(:d AS jsonb), COALESCE(:at, now()))",
                k=event.kind,
                s=event.subject,
                r=event.reason,
                d=json.dumps(dict(event.detail)),
                at=event.at,
            )

    def find(self, subject: str) -> list[AuditEvent]:
        with self._pool.connection() as db:
            rows = db.run(
                "SELECT kind, subject, reason, detail, at FROM audit_events"
                " WHERE subject = :s ORDER BY id",
                s=subject,
            )
        return [AuditEvent(k, s, r, d, at) for k, s, r, d, at in rows]

    def purge(self, before: datetime) -> int:
        with self._pool.connection() as db:
            db.run("DELETE FROM audit_events WHERE at < :t", t=before)
            return int(db.row_count)
