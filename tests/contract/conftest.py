"""Teardown for the contract tests: drop the throwaway pgvector collections and queues they create.

Only names the contract fixtures generate are touched (c<12 hex>[x], q<32 hex>), never corpus-*.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator

import pytest

from genai_platform.infrastructure.local.postgres import connect

TEST_COLLECTION = r"^c[0-9a-f]{12}x?$"
TEST_QUEUE = r"^q[0-9a-f]{32}$"


def purge_test_data(database_url: str) -> tuple[int, int]:
    db = connect(database_url)
    try:
        db.run("DELETE FROM chunks WHERE collection ~ :rx", rx=TEST_COLLECTION)
        chunks = int(db.row_count)
        db.run("DELETE FROM jobs WHERE queue ~ :rx", rx=TEST_QUEUE)
        return chunks, int(db.row_count)
    finally:
        db.close()


@pytest.fixture(scope="session", autouse=True)
def _purge_test_collections() -> Iterator[None]:
    yield
    url = os.environ.get("DATABASE_URL")
    if url:
        with contextlib.suppress(Exception):  # no database: nothing was written
            purge_test_data(url)
