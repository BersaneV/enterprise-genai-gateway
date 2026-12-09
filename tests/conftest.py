"""Shared fixtures: a migrated Postgres (pgvector) for the local adapters, fake AWS credentials."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault(
    "ENV", "local"
)  # the test suite runs the local stack; production code never defaults it


@pytest.fixture(scope="session")
def database_url() -> str:
    """Local: skipped when Postgres is down (run `make up`). CI: a missing database is an error."""
    from alembic import command
    from alembic.config import Config

    url = os.environ.get("DATABASE_URL", "")
    try:
        if not url:
            raise RuntimeError("DATABASE_URL is not set")
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    except Exception as error:
        if os.environ.get("CI"):
            raise
        pytest.skip(f"Postgres not available ({error}); run `make up`")
    return url


@pytest.fixture
def aws_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
    }.items():
        monkeypatch.setenv(key, value)
    yield
