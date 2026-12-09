"""SqlExecutor on Postgres with the genai_reader role: SELECT on the allowlisted tables only
(migration 0003). This adapter does not filter SQL itself; the database
refuses writes and other tables, which is the point (the use case filters first, as a courtesy)."""

from __future__ import annotations

import os
from urllib.parse import quote, urlparse, urlunparse

import pg8000.native

from genai_platform.application.ports import SqlPermissionError
from genai_platform.infrastructure.local.postgres import ConnectionPool

READER = "genai_reader"
REFUSED = {"42501", "25006"}  # insufficient_privilege, read_only_sql_transaction


def _default_password() -> str:
    """The development password only exists in local mode; anywhere else it must be provided."""
    if os.environ.get("ENV", "local") != "local":
        raise RuntimeError("READER_DB_PASSWORD must be set when ENV is not local")
    return "local-reader-only"


def reader_url(database_url: str, password: str | None = None) -> str:
    """The same database as the owner's URL, as genai_reader (READER_DB_PASSWORD, dev default)."""
    secret = password or os.environ.get("READER_DB_PASSWORD") or _default_password()
    url = urlparse(database_url)
    netloc = f"{READER}:{quote(secret, safe='')}@{url.hostname}" + (
        f":{url.port}" if url.port else ""
    )
    return urlunparse(url._replace(netloc=netloc))


class PostgresReadOnlyExecutor:
    def __init__(self, database_url: str) -> None:
        self._pool = ConnectionPool(database_url)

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
            columns = [c["name"] for c in db.columns or []]
        return columns, [list(r) for r in (rows or [])[:max_rows]]
