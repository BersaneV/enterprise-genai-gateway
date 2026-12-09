"""pg8000 connections from a postgresql:// URL, and a small bounded pool shared by threads."""

from __future__ import annotations

import contextlib
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.native

MAX_CONNECTIONS = 4  # per adapter; the API runs a handful of request and background threads


def connect(database_url: str) -> pg8000.native.Connection:
    url = urlparse(database_url)
    options = parse_qs(url.query)
    return pg8000.native.Connection(
        user=unquote(url.username or ""),
        password=unquote(url.password or "") or None,
        host=url.hostname or "127.0.0.1",
        port=url.port or 5432,
        database=url.path.lstrip("/") or None,
        application_name=options.get("application_name", ["genai-gateway"])[0],
    )


class ConnectionPool:
    """At most `size` pg8000 connections (a connection is not thread-safe, so each one is lent to a
    single thread at a time). A borrower waits when all are busy; a broken connection is dropped."""

    def __init__(
        self, database_url: str, size: int = MAX_CONNECTIONS, timeout: float = 30.0
    ) -> None:
        self._url, self._size, self._timeout = database_url, size, timeout
        self._idle: queue.LifoQueue[pg8000.native.Connection] = queue.LifoQueue()
        self._opened = 0
        self._lock = threading.Lock()
        with self.connection():  # fail fast on a bad URL or a database that is down
            pass

    @contextmanager
    def connection(self) -> Iterator[pg8000.native.Connection]:
        conn = self._borrow()
        try:
            yield conn
        except pg8000.exceptions.InterfaceError:
            self._discard(conn)
            raise
        except BaseException:
            self._idle.put(conn)
            raise
        self._idle.put(conn)

    def _borrow(self) -> pg8000.native.Connection:
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            grow = self._opened < self._size
            if grow:
                self._opened += 1
        if grow:
            try:
                return connect(self._url)
            except BaseException:
                with self._lock:
                    self._opened -= 1
                raise
        try:
            return self._idle.get(timeout=self._timeout)
        except queue.Empty:
            raise TimeoutError(f"no Postgres connection free after {self._timeout}s") from None

    def _discard(self, conn: pg8000.native.Connection) -> None:
        with self._lock:
            self._opened -= 1
        with contextlib.suppress(Exception):  # already broken; the pool only forgets it
            conn.close()
