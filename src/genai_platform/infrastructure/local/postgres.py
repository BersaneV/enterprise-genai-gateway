"""pg8000 connection from a postgresql:// URL."""

from __future__ import annotations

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
