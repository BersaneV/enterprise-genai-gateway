"""Text-to-SQL safety rules for generated SQL (the first layer; the read-only role is the last)."""

from __future__ import annotations

import re
from collections.abc import Collection

_WRITE = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|do|vacuum"
    r"|analyze|reindex|cluster|comment|lock|listen|notify|set|reset|refresh|execute)\b",
    re.IGNORECASE,
)
# A call is allowed only when the function is on this list. Functions can change the state of the
# connection (set_config, pg_sleep, pg_advisory_lock), read files of the server or call out of the
# database, so "not on the list" is the safe default; plain reporting queries need very few.
SAFE_FUNCTIONS = frozenset(
    [
        "abs",
        "avg",
        "bool_and",
        "bool_or",
        "cast",
        "ceil",
        "ceiling",
        "char_length",
        "coalesce",
        "concat",
        "count",
        "date_part",
        "date_trunc",
        "dense_rank",
        "extract",
        "first_value",
        "floor",
        "greatest",
        "lag",
        "last_value",
        "lead",
        "least",
        "left",
        "length",
        "lower",
        "ltrim",
        "max",
        "min",
        "nullif",
        "position",
        "rank",
        "replace",
        "right",
        "round",
        "row_number",
        "rtrim",
        "split_part",
        "string_agg",
        "substr",
        "substring",
        "sum",
        "to_char",
        "trim",
        "upper",
    ]
)
# Words that may precede "(" without being a function call.
_NOT_CALLS = frozenset(
    [
        "all",
        "and",
        "any",
        "as",
        "between",
        "by",
        "case",
        "else",
        "except",
        "exists",
        "filter",
        "from",
        "group",
        "having",
        "ilike",
        "in",
        "intersect",
        "join",
        "like",
        "not",
        "on",
        "or",
        "over",
        "select",
        "some",
        "then",
        "union",
        "using",
        "values",
        "when",
        "where",
        "with",
    ]
)
_CALL = re.compile(r"((?:[A-Za-z_]\w*\s*\.\s*)*[A-Za-z_]\w*)\s*\(")
_TABLE = re.compile(r"\b(?:from|join)\s+([A-Za-z_][\w.]*)", re.IGNORECASE)
_CTE = re.compile(r"\b([A-Za-z_]\w*)\s+as\s*\(", re.IGNORECASE)


class UnsafeSqlError(ValueError):
    pass


def check_select(sql: str, allowed_tables: Collection[str]) -> str:
    """Return the statement if it is one read-only SELECT over allowed tables; raise otherwise."""
    statement = sql.strip().rstrip(";").strip()
    if not statement:
        raise UnsafeSqlError("empty statement")
    scan = re.sub(r"'(?:[^']|'')*'", "''", statement)  # literals may hold any word
    if ";" in scan:
        raise UnsafeSqlError("only one statement is allowed")
    if "--" in scan or "/*" in scan:
        raise UnsafeSqlError("comments are not allowed")
    if any(ch in scan for ch in '"$\\'):
        raise UnsafeSqlError("quoted identifiers, dollar quoting and backslashes are not allowed")
    if not re.match(r"(select|with)\b", statement, re.IGNORECASE):
        raise UnsafeSqlError("only SELECT queries are allowed")
    if match := _WRITE.search(scan):
        raise UnsafeSqlError(f"keyword {match.group(1).upper()} is not allowed")
    ctes = {c.lower() for c in _CTE.findall(scan)}
    tables = {t.lower().split(".")[-1] for t in _TABLE.findall(scan)} - ctes
    outside = sorted(tables - {t.lower() for t in allowed_tables})
    if outside:
        raise UnsafeSqlError(f"tables outside the allowlist: {', '.join(outside)}")
    if not tables:
        raise UnsafeSqlError("the query reads no allowed table")
    for call in _CALL.findall(scan):
        name = call.lower().replace(" ", "")
        if name not in _NOT_CALLS and name not in SAFE_FUNCTIONS:
            raise UnsafeSqlError(f"function {name} is not allowed")
    return statement
