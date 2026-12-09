"""Governance: audit events, the text-to-SQL tables (seeded from the corpus CSVs) and the role
genai_reader that text-to-SQL runs as: SELECT on those two tables and nothing else.

Writes fail on privileges (SQLSTATE 42501), not on a read-only transaction: the privilege check is
the boundary; the large-object functions (writes a bare role can do through a SELECT) and TEMP on
the database are revoked from PUBLIC (CREATE on schema public is, by default, since Postgres 15).
"""

import csv
import os
from pathlib import Path

from alembic import op
from sqlalchemy import text

revision = "0003"
down_revision = "0002"
CORPUS = Path(__file__).resolve().parents[3] / "data" / "corpus" / "files"
TABLES = ("retention_schedule", "security_controls")
TEMP = "REVOKE TEMPORARY ON DATABASE %I FROM PUBLIC"  # no temp tables either
LARGE_OBJECT_WRITES = (
    "lo_create(oid), lo_creat(integer), lo_from_bytea(oid, bytea), lo_import(text),"
    " lo_import(text, oid), lo_put(oid, bigint, bytea), lo_unlink(oid), lowrite(integer, bytea)"
)


def _rows(name: str) -> list[dict[str, str]]:
    with (CORPUS / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def reader_password() -> str:
    """The operator's READER_DB_PASSWORD; the development default only when ENV is explicitly local."""
    password = os.environ.get("READER_DB_PASSWORD")
    if password:
        return password
    if os.environ.get("ENV") != "local":
        raise RuntimeError("READER_DB_PASSWORD must be set unless ENV is explicitly local")
    return "local-reader-only"  # noqa: S105 - development default


def upgrade() -> None:
    op.execute("""
        CREATE TABLE audit_events (
            id      bigserial PRIMARY KEY,
            kind    text NOT NULL,
            subject text NOT NULL,
            reason  text NOT NULL DEFAULT '',
            detail  jsonb NOT NULL DEFAULT '{}',
            at      timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX audit_events_by_subject ON audit_events (subject, id)")
    op.execute("CREATE INDEX audit_events_by_time ON audit_events (at)")
    op.execute("CREATE INDEX conversation_messages_by_time ON conversation_messages (created_at)")
    op.execute("""
        CREATE TABLE retention_schedule (
            record_type      text PRIMARY KEY,
            system_of_record text NOT NULL,
            retention_period text NOT NULL,
            disposal_method  text NOT NULL,
            owner            text NOT NULL
        )
    """)
    op.execute("""
        CREATE TABLE security_controls (
            identifier   text PRIMARY KEY,
            name         text NOT NULL,
            family       text NOT NULL,
            control_text text NOT NULL
        )
    """)
    bind = op.get_bind()
    for row in _rows("policies/data-retention-schedule.csv"):
        bind.execute(
            text(
                "INSERT INTO retention_schedule VALUES (:record_type, :system_of_record,"
                " :retention_period, :disposal_method, :owner)"
            ),
            row,
        )
    for row in _rows("nist-sp800-53r5-ac-ia-controls.csv"):
        bind.execute(
            text(
                "INSERT INTO security_controls VALUES (:identifier, :name, :family, :control_text)"
            ),
            row,
        )
    password = reader_password().replace("'", "''")
    op.execute(f"""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'genai_reader') THEN
            CREATE ROLE genai_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS
              PASSWORD '{password}';
          END IF;
        END $$
    """)  # the password comes from the operator's environment, quotes escaped
    op.execute("ALTER ROLE genai_reader SET statement_timeout = '5s'")
    op.execute("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM genai_reader")
    op.execute(f"GRANT SELECT ON {', '.join(TABLES)} TO genai_reader")
    op.execute(f"REVOKE EXECUTE ON FUNCTION {LARGE_OBJECT_WRITES} FROM PUBLIC")
    op.execute(f"DO $$ BEGIN EXECUTE format({TEMP!r}, current_database()); END $$")


def downgrade() -> None:
    op.execute(f"GRANT EXECUTE ON FUNCTION {LARGE_OBJECT_WRITES} TO PUBLIC")
    grant_temp = TEMP.replace("REVOKE", "GRANT").replace(" FROM ", " TO ")
    op.execute(f"DO $$ BEGIN EXECUTE format({grant_temp!r}, current_database()); END $$")
    op.execute(f"REVOKE ALL ON {', '.join(TABLES)} FROM genai_reader")
    op.execute("DROP ROLE IF EXISTS genai_reader")
    op.execute("DROP TABLE security_controls")
    op.execute("DROP TABLE retention_schedule")
    op.execute("DROP INDEX conversation_messages_by_time")
    op.execute("DROP TABLE audit_events")
