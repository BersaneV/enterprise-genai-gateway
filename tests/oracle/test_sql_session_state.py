"""Oracle (slice 4, C1): text-to-SQL cannot change the state of a pooled connection, and the development
password of the reader role exists only when ENV is explicitly `local`."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from genai_platform.domain.sql import UnsafeSqlError, check_select
from genai_platform.infrastructure.local.postgres import connect
from genai_platform.infrastructure.local.sql import PostgresReadOnlyExecutor, reader_url

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = ["retention_schedule", "security_controls"]
SESSION_STATE = [
    "SELECT set_config('statement_timeout', '0', false) FROM retention_schedule",
    "SELECT set_config('search_path', 'pg_temp', false) FROM security_controls LIMIT 1",
    "SELECT pg_catalog.set_config('statement_timeout', '0', false) FROM retention_schedule",
    "SELECT \"set_config\"('statement_timeout', '0', false) FROM retention_schedule",
    "SELECT pg_sleep(30) FROM retention_schedule",
    "SELECT pg_sleep_for('1 hour') FROM retention_schedule",
    "SELECT pg_advisory_lock(42) FROM retention_schedule",
    "SELECT pg_try_advisory_lock(42) FROM retention_schedule",
    "SELECT pg_advisory_xact_lock(1, 2) FROM retention_schedule",
    "SELECT pg_terminate_backend(pid) FROM retention_schedule",
    "SELECT pg_read_file('/etc/passwd') FROM retention_schedule",
    "SELECT nextval('audit_events_id_seq') FROM retention_schedule",
    "SELECT lo_import('/etc/passwd') FROM retention_schedule",
    "SELECT dblink('x', 'y') FROM retention_schedule",
    "SELECT $$x$$ FROM retention_schedule",
]
LEGITIMATE = [
    "SELECT record_type FROM retention_schedule WHERE owner ILIKE '%people%' ORDER BY record_type",
    "SELECT count(*) AS n, owner FROM retention_schedule GROUP BY owner HAVING count(*) > 1",
    "SELECT lower(name), length(control_text) FROM security_controls WHERE identifier IN ('AC-7', 'AC-2')",
    "SELECT coalesce(owner, 'none') FROM retention_schedule WHERE EXISTS (SELECT 1 FROM security_controls WHERE family = 'AC')",
    "SELECT identifier, CASE WHEN family = 'AC' THEN 'access' ELSE 'other' END FROM security_controls",
    "WITH owners AS (SELECT owner FROM retention_schedule) SELECT upper(owner) FROM owners",
    "SELECT identifier, row_number() OVER (PARTITION BY family ORDER BY identifier) FROM security_controls",
]


@pytest.mark.parametrize("sql", SESSION_STATE)
def test_functions_that_change_the_session_are_refused(sql: str) -> None:
    with pytest.raises(UnsafeSqlError):
        check_select(sql, ALLOWED)


@pytest.mark.parametrize("sql", LEGITIMATE)
def test_ordinary_queries_still_pass(sql: str) -> None:
    assert check_select(sql, ALLOWED) == sql


def _setting(executor: PostgresReadOnlyExecutor, name: str) -> object:
    return executor.query(f"SELECT current_setting('{name}')")[1][0][0]


def test_a_pooled_connection_comes_back_clean(database_url: str) -> None:
    """Even a statement that got past validation (a future gap) leaves no state behind: one
    connection in the pool, so the next query is guaranteed to reuse the dirty one."""
    executor = PostgresReadOnlyExecutor(reader_url(database_url), pool_size=1)
    assert _setting(executor, "statement_timeout") == "5s"
    executor.query("SELECT set_config('statement_timeout', '0', false)")
    executor.query("SELECT set_config('search_path', 'pg_temp', false)")
    assert _setting(executor, "statement_timeout") == "5s"
    assert _setting(executor, "search_path") != "pg_temp"


def test_session_advisory_locks_do_not_outlive_the_query(database_url: str) -> None:
    executor = PostgresReadOnlyExecutor(reader_url(database_url), pool_size=1)
    executor.query("SELECT pg_advisory_lock(424242)")
    other = connect(database_url)
    try:
        assert other.run("SELECT pg_try_advisory_lock(424242)") == [[True]], "the lock was kept by the pooled connection"
    finally:
        other.run("SELECT pg_advisory_unlock_all()")
        other.close()


def test_the_default_reader_password_needs_an_explicit_local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("READER_DB_PASSWORD", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    with pytest.raises(RuntimeError, match="READER_DB_PASSWORD"):
        reader_url("postgresql://genai:x@127.0.0.1:5432/genai")
    monkeypatch.setenv("ENV", "local")
    assert "genai_reader:local-reader-only@" in reader_url("postgresql://genai:x@127.0.0.1:5432/genai")
    monkeypatch.setenv("READER_DB_PASSWORD", "operator-chosen")
    monkeypatch.delenv("ENV")
    assert "operator-chosen@" in reader_url("postgresql://genai:x@127.0.0.1:5432/genai")


def test_the_migration_refuses_the_default_password_without_an_explicit_local_env(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("migration_0003", ROOT / "db/migrations/versions/0003_governance.py")
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    monkeypatch.delenv("READER_DB_PASSWORD", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    with pytest.raises(RuntimeError, match="READER_DB_PASSWORD"):
        migration.reader_password()
    monkeypatch.setenv("ENV", "aws")
    with pytest.raises(RuntimeError, match="READER_DB_PASSWORD"):
        migration.reader_password()
    monkeypatch.setenv("ENV", "local")
    assert migration.reader_password() == "local-reader-only"
