"""Regressions found by the review of slice 5a round 4: the SQL guard and Postgres must read the
same statement, and no catalog document or AppConfig failure may take the gateway down."""

from __future__ import annotations

import io
from typing import Any

import pytest

from genai_platform.domain.models import CatalogError
from genai_platform.domain.sql import UnsafeSqlError, check_select
from genai_platform.infrastructure.aws.appconfig import AppConfigCatalog
from genai_platform.infrastructure.local.catalog import FileModelCatalog

ALLOWED = ["retention_schedule"]
CTE = "WITH security_controls{} AS (SELECT * FROM retention_schedule) SELECT identifier FROM security_controls"
VALID = b"""
version: 1
models: {small: {roles: ['*']}}
routing: {default: small}
"""
HUGE_VERSION = VALID.replace(b"version: 1", b"version: 0x" + b"f" * 5000)


@pytest.mark.parametrize(
    "statement",
    [
        CTE.format("\u00a0"),
        CTE.format("\u2003"),
        CTE.format("\x1c"),
        "SELECT * FROM retention_schedule r JOIN pg_loc\u212as l ON true",
        "SELECT record_type FROM retention_schedule WHERE owner = E'\\'' UNION SELECT identifier "
        "FROM security_controls WHERE 'a' = 'a'",
    ],
    ids=["nbsp", "em-space", "control-char", "kelvin", "escape-string"],
)
def test_a_statement_postgres_would_read_differently_is_refused(statement: str) -> None:
    with pytest.raises(UnsafeSqlError):
        check_select(statement, ALLOWED)


def test_non_ascii_text_inside_a_literal_is_still_allowed() -> None:
    check_select("SELECT * FROM retention_schedule WHERE owner = 'Gest\u00e3o'", ALLOWED)


def test_a_huge_version_keeps_the_last_valid_file_catalog(tmp_path: Any) -> None:
    path = tmp_path / "models.yaml"
    path.write_bytes(VALID)
    catalog = FileModelCatalog(path)
    path.write_bytes(HUGE_VERSION)
    assert catalog.current().version == "1"
    assert catalog.last_error


class FakeAppConfig:
    def __init__(self, bodies: list[Any]) -> None:
        self.bodies, self.sessions = bodies, 0

    def start_configuration_session(self, **_: Any) -> dict[str, str]:
        self.sessions += 1
        return {"InitialConfigurationToken": f"s{self.sessions}"}

    def get_latest_configuration(self, **_: Any) -> dict[str, Any]:
        body = self.bodies.pop(0)
        return {"NextPollConfigurationToken": "next", "Configuration": body}


class BrokenBody:
    def read(self) -> bytes:
        raise OSError("connection reset")


def test_a_body_that_cannot_be_read_is_asked_again_from_a_new_session() -> None:
    client = FakeAppConfig([BrokenBody(), io.BytesIO(VALID)])
    now = [0.0]
    catalog = AppConfigCatalog(
        client, application="a", environment="e", profile="p", poll_seconds=30, clock=lambda: now[0]
    )
    with pytest.raises(CatalogError):
        catalog.current()
    now[0] = 31.0
    assert catalog.current().version == "1"
    assert client.sessions == 2


def test_a_table_of_another_schema_is_not_the_allowed_table() -> None:
    with pytest.raises(UnsafeSqlError):
        check_select("SELECT * FROM other.retention_schedule", ALLOWED)
    check_select("SELECT * FROM public.retention_schedule", ALLOWED)
