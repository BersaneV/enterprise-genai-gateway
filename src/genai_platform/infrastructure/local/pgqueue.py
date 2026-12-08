"""JobQueue on Postgres: FOR UPDATE SKIP LOCKED lets many workers claim jobs without blocking."""

from __future__ import annotations

import json
from collections.abc import Mapping

from genai_platform.application.ports import Job
from genai_platform.infrastructure.local.postgres import connect


class PostgresJobQueue:
    def __init__(self, database_url: str, queue: str = "ingest", lease_seconds: int = 600) -> None:
        self._db, self._queue, self._lease = connect(database_url), queue, lease_seconds

    def enqueue(self, payload: Mapping[str, str]) -> str:
        rows = self._db.run(
            "INSERT INTO jobs (queue, payload) VALUES (:q, CAST(:p AS jsonb)) RETURNING id",
            q=self._queue,
            p=json.dumps(dict(payload)),
        )
        return str(rows[0][0])

    def claim(self) -> Job | None:
        # A running job whose lease expired (crashed worker) becomes claimable again.
        rows = self._db.run(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_at = now()"
            " WHERE id = (SELECT id FROM jobs WHERE queue = :q AND (status = 'queued'"
            "   OR locked_at < now() - make_interval(secs => :lease))"
            "   ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1)"
            " RETURNING id, payload, attempts",
            q=self._queue,
            lease=self._lease,
        )
        if not rows:
            return None
        job_id, payload, attempts = rows[0]
        return Job(str(job_id), {str(k): str(v) for k, v in payload.items()}, int(attempts))

    def complete(self, job: Job) -> None:
        self._db.run("DELETE FROM jobs WHERE id = :id", id=int(job.id))

    def fail(self, job: Job) -> None:
        self._db.run(
            "UPDATE jobs SET status = 'queued', locked_at = NULL WHERE id = :id", id=int(job.id)
        )
