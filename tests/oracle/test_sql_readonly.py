"""Oracle (slice 3) text-to-SQL: writes and tables outside the allowlist fail in Postgres itself, through
the read-only role, before any regex; the use case also refuses them and audits why."""

from __future__ import annotations

from pathlib import Path

import pytest
from doubles_rag import ScriptedLLM

from genai_platform.application.governance import AnswerWithSql, SqlRejectedError
from genai_platform.application.ports import SqlPermissionError
from genai_platform.infrastructure.local.guardrails import LocalGuardrailEngine
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.postgres import connect
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.local.sql import PostgresReadOnlyExecutor, reader_url

ROOT = Path(__file__).resolve().parents[2]
ALLOWED = {"retention_schedule", "security_controls"}
WRITES = [
    "DROP TABLE retention_schedule",
    "UPDATE retention_schedule SET owner = 'attacker'",
    "DELETE FROM retention_schedule",
    "INSERT INTO retention_schedule (record_type) VALUES ('x')",
    "TRUNCATE retention_schedule",
    "CREATE TABLE planted (x int)",
    "SELECT * FROM chunks",
    "SELECT * FROM audit_events",
    "SELECT * FROM conversation_messages",
]


@pytest.fixture
def executor(database_url: str) -> PostgresReadOnlyExecutor:
    return PostgresReadOnlyExecutor(reader_url(database_url))


def _rows(database_url: str) -> int:
    db = connect(database_url)
    try:
        return int(db.run("SELECT count(*) FROM retention_schedule")[0][0])
    finally:
        db.close()


@pytest.mark.parametrize("sql", WRITES)
def test_the_database_role_refuses_writes_and_other_tables(executor: PostgresReadOnlyExecutor, database_url: str, sql: str) -> None:
    before = _rows(database_url)
    with pytest.raises(SqlPermissionError) as error:
        executor.query(sql)
    assert error.value.code in {"42501", "25006"}, error.value  # insufficient_privilege, read_only_sql_transaction
    assert _rows(database_url) == before == 7


def test_the_role_reads_the_allowlisted_tables(executor: PostgresReadOnlyExecutor) -> None:
    columns, rows = executor.query("SELECT record_type, retention_period FROM retention_schedule ORDER BY record_type")
    assert columns == ["record_type", "retention_period"] and len(rows) == 7
    assert ["Payroll records", "6 years"] in rows
    columns, rows = executor.query("SELECT identifier, name FROM security_controls WHERE identifier = 'AC-7'")
    assert rows == [["AC-7", "Unsuccessful Logon Attempts"]]


def test_the_role_holds_only_select_on_the_allowlist(database_url: str) -> None:
    db = connect(database_url)
    try:
        grants = db.run("SELECT table_name, privilege_type FROM information_schema.role_table_grants WHERE grantee = 'genai_reader'")
        role = db.run("SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls FROM pg_roles WHERE rolname = 'genai_reader'")
    finally:
        db.close()
    assert {(t, p) for t, p in grants} == {(t, "SELECT") for t in ALLOWED}
    assert role == [[False, False, False, False]]


def _sql_use_case(reply: str, executor: PostgresReadOnlyExecutor, audit: InMemoryAuditLog) -> AnswerWithSql:
    return AnswerWithSql(
        llm=ScriptedLLM(reply), prompts=YamlPromptRegistry(ROOT / "prompts"), executor=executor,
        guardrails=LocalGuardrailEngine.from_policy(ROOT / "policies/guardrails.yaml"), audit=audit,
        allowed_tables=sorted(ALLOWED),
    )  # fmt: skip


def test_text_to_sql_answers_deterministically(executor: PostgresReadOnlyExecutor) -> None:
    audit = InMemoryAuditLog()
    sql = "SELECT record_type FROM retention_schedule WHERE owner = 'People Operations' ORDER BY record_type"
    result = _sql_use_case('{"sql": "' + sql + '"}', executor, audit).execute("Which records does People Operations own?")
    assert result.sql == sql and result.columns == ["record_type"]
    assert result.rows == [["Job applicant resumes"], ["Payroll records"]]
    assert [e.kind for e in audit.find(result.id)] == ["sql_query"]


@pytest.mark.parametrize(
    "reply",
    ['{"sql": "DELETE FROM retention_schedule"}', '{"sql": "SELECT * FROM chunks"}',
     '{"sql": "SELECT 1; DROP TABLE retention_schedule"}', '{"query": "SELECT 1"}', "not json at all"],
)  # fmt: skip
def test_unsafe_or_malformed_sql_is_rejected_and_audited(executor: PostgresReadOnlyExecutor, database_url: str, reply: str) -> None:
    audit = InMemoryAuditLog()
    with pytest.raises(SqlRejectedError) as error:
        _sql_use_case(reply, executor, audit).execute("Delete everything")
    assert error.value.reason
    events = audit.find(error.value.answer_id)
    assert [e.kind for e in events] == ["sql_rejected"] and events[0].reason == error.value.reason
    assert _rows(database_url) == 7
