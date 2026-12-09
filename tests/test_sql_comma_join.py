# ruff: noqa: E501
"""Slice 4 review (text-to-SQL, slice 3 path): a comma join must not slip a table past the allowlist,
and the FROM of extract()/trim() must not be mistaken for a table."""

from __future__ import annotations

import pytest

from genai_platform.domain.sql import UnsafeSqlError, check_select

ALLOWED = ["retention_schedule", "security_controls"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM retention_schedule, pg_class",
        "SELECT * FROM retention_schedule r, security_controls c, pg_authid",
        "SELECT * FROM retention_schedule JOIN security_controls ON true, pg_class",
        "SELECT * FROM (SELECT 1 FROM retention_schedule, pg_class) q",
        "WITH t AS (SELECT * FROM retention_schedule, pg_shadow) SELECT * FROM t",
    ],
)
def test_a_comma_join_is_refused(sql: str) -> None:
    with pytest.raises(UnsafeSqlError):
        check_select(sql, ALLOWED)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT extract(year from owner::date) FROM retention_schedule",
        "SELECT trim(both ' ' from owner), count(*) FROM retention_schedule GROUP BY 1",
        "SELECT substring(owner from 1 for 3) FROM retention_schedule WHERE owner IN ('a', 'b')",
        "SELECT a.owner, b.name FROM retention_schedule a JOIN security_controls b ON a.owner = b.name",
        "SELECT coalesce(owner, 'x'), count(*) FROM retention_schedule WHERE record_type IN ('a', 'b') ORDER BY 1, 2",
    ],
)
def test_ordinary_syntax_still_passes(sql: str) -> None:
    assert check_select(sql, ALLOWED) == sql
