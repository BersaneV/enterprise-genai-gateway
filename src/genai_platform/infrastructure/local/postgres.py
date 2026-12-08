"""pg8000 connection from a postgresql:// URL."""

from __future__ import annotations

import threading
from urllib.parse import unquote, urlparse

import pg8000.native


def connect(database_url: str) -> pg8000.native.Connection:
    url = urlparse(database_url)
    return pg8000.native.Connection(
        user=unquote(url.username or ""),
        password=unquote(url.password or "") or None,
        host=url.hostname or "127.0.0.1",
        port=url.port or 5432,
        database=url.path.lstrip("/") or None,
    )


class PerThreadConnection:
    """One pg8000 connection per thread: a pg8000 connection is not thread-safe, and the API runs
    requests and background jobs on thread pools. Connections live as long as their (pooled) thread.
    """

    def __init__(self, database_url: str) -> None:
        self._url, self._local = database_url, threading.local()
        _ = self.db  # fail fast on a bad URL or a database that is down

    @property
    def db(self) -> pg8000.native.Connection:
        conn: pg8000.native.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._local.conn = connect(self._url)
        return conn
