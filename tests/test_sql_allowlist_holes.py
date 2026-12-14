"""Slice 4 review residue: forms of FROM that hid a table from the text-to-SQL allowlist."""

from __future__ import annotations

import pytest

from genai_platform.domain.sql import UnsafeSqlError, check_select

ALLOWED = ["retention_schedule", "security_controls"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM (pg_class c JOIN retention_schedule r ON true)",
        "SELECT * FROM ((retention_schedule r JOIN security_controls s ON true)"
        " JOIN pg_class c ON true)",
        "SELECT * FROM retention_schedule r JOIN (pg_class c JOIN security_controls s ON true)"
        " ON true",
        "WITH x AS (TABLE pg_class) SELECT * FROM x JOIN retention_schedule r ON true",
        "SELECT * FROM (TABLE pg_class) x JOIN retention_schedule r ON true",
        "SELECT * FROM retention_schedule r JOIN (TABLE pg_authid) a ON true",
    ],
)
def test_a_table_hidden_behind_parentheses_or_table_shorthand_is_refused(sql: str) -> None:
    with pytest.raises(UnsafeSqlError, match="outside the allowlist"):
        check_select(sql, ALLOWED)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM (retention_schedule r JOIN security_controls s ON true)",
        "SELECT * FROM (SELECT * FROM retention_schedule) t",
        "SELECT * FROM retention_schedule r JOIN (VALUES (1)) v ON true",
        "WITH t AS (SELECT * FROM retention_schedule) SELECT * FROM t",
        "SELECT from_date FROM retention_schedule",
    ],
)
def test_the_forms_the_fix_must_not_break_still_pass(sql: str) -> None:
    assert check_select(sql, ALLOWED) == sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT trim(name) FROM pg_class",
        "SELECT upper(trim(x)), 1 FROM pg_authid",
        "SELECT substring(x, 1, 2) FROM pg_class",
        "SELECT extract(year FROM (SELECT now())) FROM pg_class",
    ],
)
def test_a_call_that_closes_before_its_own_from_cannot_hide_the_real_from(sql: str) -> None:
    """`trim(x) FROM pg_class` is a call followed by a table: if the syntax-FROM rule could span a
    closing parenthesis, the real FROM would be taken for part of the call and never checked."""
    with pytest.raises(UnsafeSqlError, match="outside the allowlist"):
        check_select(sql, ALLOWED)


def test_the_from_inside_extract_and_trim_is_still_syntax() -> None:
    sql = "SELECT extract(year FROM d), trim(both ' ' FROM name) FROM retention_schedule"
    assert check_select(sql, ALLOWED) == sql
