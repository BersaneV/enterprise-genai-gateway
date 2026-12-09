"""SqlExecutor on Postgres with the genai_reader role: SELECT on the allowlisted tables only
(migration 0003). This adapter does not filter SQL itself; the database
refuses writes and other tables, which is the point (the use case filters first, as a courtesy)."""

from __future__ import annotations

import contextlib
import os
from urllib.parse import quote, urlparse, urlunparse

import pg8000.exceptions
import pg8000.native

from genai_platform.application.ports import SqlPermissionError
from genai_platform.infrastructure.local.postgres import MAX_CONNECTIONS, ConnectionPool

READER = "genai_reader"
REFUSED = {"42501", "25006"}  # insufficient_privilege, read_only_sql_transaction


def _default_password() -> str:
    """The development password only exists when ENV is explicitly `local`; an unset ENV is not local."""
    if os.environ.get("ENV") != "local":
        raise RuntimeError("READER_DB_PASSWORD must be set unless ENV is explicitly local")
    return "local-reader-only"


def reader_url(database_url: str, password: str | None = None) -> str:
    """The same database as the owner's URL, as genai_reader (READER_DB_PASSWORD, dev default)."""
    secret = password or os.environ.get("READER_DB_PASSWORD") or _default_password()
    url = urlparse(database_url)
    netloc = f"{READER}:{quote(secret, safe='')}@{url.hostname}" + (
        f":{url.port}" if url.port else ""
    )
    return urlunparse(url._replace(netloc=netloc))


def _reset(db: pg8000.native.Connection) -> None:
    """Hand the connection back as new: DISCARD ALL drops settings, session advisory locks and temp
    state. A connection that cannot be reset is closed and the pool forgets it."""
    try:
        db.run("DISCARD ALL")
    except Exception as error:
        with contextlib.suppress(Exception):
            db.close()
        raise pg8000.exceptions.InterfaceError(
            "connection could not be reset and was closed"
        ) from error


class PostgresReadOnlyExecutor:
    def __init__(self, database_url: str, pool_size: int = MAX_CONNECTIONS) -> None:
        self._pool = ConnectionPool(database_url, size=pool_size)

    def query(self, sql: str, max_rows: int = 100) -> tuple[list[str], list[list[object]]]:
        with self._pool.connection() as db:
            try:
                rows = db.run(sql)
            except pg8000.native.DatabaseError as error:
                code = (
                    str(error.args[0].get("C", ""))
                    if error.args and isinstance(error.args[0], dict)
                    else ""
                )
                if code in REFUSED:
                    raise SqlPermissionError(str(error.args[0].get("M", error)), code) from error
                raise
            finally:
                columns = [c["name"] for c in db.columns or []] if db.columns else []
                _reset(db)
        return columns, [list(r) for r in (rows or [])[:max_rows]]
