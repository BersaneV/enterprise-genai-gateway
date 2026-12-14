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
# A table follows FROM or JOIN, possibly behind parentheses that group a join
# (`FROM (a JOIN b ...)`), and after the `TABLE x` shorthand (`WITH x AS (TABLE pg_class)`). A name
# that is really the start of a subquery (`FROM (SELECT ...)`) is not a table.
_TABLE = re.compile(r"\b(?:from|join)\b\s*((?:\(\s*)*)([A-Za-z_][\w.]*)", re.IGNORECASE)
_TABLE_SHORTHAND = re.compile(r"\btable\s+([A-Za-z_][\w.]*)", re.IGNORECASE)
_SUBQUERY_START = frozenset(["select", "with", "values", "table"])
_CTE = re.compile(r"(?:with\s+|,\s*)([A-Za-z_]\w*)\s+as\s*\(", re.IGNORECASE)
# `extract(year from col)`, `trim(both ' ' from col)`: that FROM is syntax, not a table.
_SYNTAX_FROM = re.compile(r"\b(extract|trim|substring)\s*\(([^()]*?)\bfrom\b", re.IGNORECASE)
_FROM = re.compile(r"\bfrom\b", re.IGNORECASE)
_CLAUSE_END = re.compile(
    r"(where|group|order|having|limit|offset|union|intersect|except|fetch|window|for)\b",
    re.IGNORECASE,
)


def _has_comma_join(scan: str) -> bool:
    """True when a FROM clause lists tables separated by commas (`FROM a, pg_class`): the allowlist
    only sees the first name there, so every join must be an explicit JOIN."""
    for found in _FROM.finditer(scan):
        depth, i = 0, found.end()
        while i < len(scan):
            ch = scan[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break  # the end of the subquery this FROM belongs to
                depth -= 1
            elif depth == 0:
                if ch == ",":
                    return True
                if not scan[i - 1].isalnum() and scan[i - 1] != "_" and _CLAUSE_END.match(scan, i):
                    break
            i += 1
    return False


class UnsafeSqlError(ValueError):
    pass


def _tables_read(scan: str) -> set[str]:
    # Only top-level, complete non-recursive CTEs are visible aliases.
    scan = re.sub(r"\s*\.\s*", ".", scan)  # whitespace around schema separators
    visible: dict[str, int] = {}
    start = 0
    while match := _CTE.match(scan, start):
        depth = 1
        for end in range(match.end(), len(scan)):
            depth += (scan[end] == "(") - (scan[end] == ")")
            if depth == 0:
                visible[match[1].lower()] = end
                start = end + 1
                while start < len(scan) and scan[start].isspace():
                    start += 1
                break
        else:
            raise UnsafeSqlError("unterminated CTE")
    found = set()
    for pattern in (_TABLE_SHORTHAND, _TABLE):
        for ref in pattern.finditer(scan):
            name = ref[pattern.groups].lower()
            if pattern is _TABLE and ref[1] and name in _SUBQUERY_START:
                continue
            if ref.start() < visible.get(name, len(scan)):
                # Only `public` is the bare name: `other.t` is another relation than `t`.
                found.add(name.removeprefix("public."))
    return found


def _scan(statement: str) -> str:
    """The statement with literals blanked and the syntax-only FROMs neutralised."""
    scan = re.sub(r"'(?:[^']|'')*'", "''", statement)  # literals may hold any word
    return _SYNTAX_FROM.sub(r"\1(\2 +", scan)


def tables_read(statement: str) -> frozenset[str]:
    """The tables a statement that passed `check_select` reads (lower case, no schema)."""
    return frozenset(_tables_read(_scan(statement.strip().rstrip(";").strip())))


def check_select(sql: str, allowed_tables: Collection[str]) -> str:
    """Return the statement if it is one read-only SELECT over allowed tables; raise otherwise."""
    statement = sql.strip().rstrip(";").strip()
    if not statement:
        raise UnsafeSqlError("empty statement")
    scan = _scan(statement)
    if ";" in scan:
        raise UnsafeSqlError("only one statement is allowed")
    if "--" in scan or "/*" in scan:
        raise UnsafeSqlError("comments are not allowed")
    # The guard must read the text the way Postgres does. Outside string literals, Python's `\s` and
    # case folding disagree with it (U+00A0, U+212A, \x1c), and a backslash (E'...') moves where a
    # literal ends: refuse instead of guessing.
    if not scan.isascii() or any(ch < " " and ch not in "\t\n\r" for ch in scan):
        raise UnsafeSqlError("only printable ASCII is allowed outside string literals")
    if "\\" in statement or any(ch in scan for ch in '"$'):
        raise UnsafeSqlError("quoted identifiers, dollar quoting and backslashes are not allowed")
    if not re.match(r"(select|with)\b", statement, re.IGNORECASE):
        raise UnsafeSqlError("only SELECT queries are allowed")
    if match := _WRITE.search(scan):
        raise UnsafeSqlError(f"keyword {match.group(1).upper()} is not allowed")
    if _has_comma_join(scan):
        raise UnsafeSqlError("comma joins are not allowed: write an explicit JOIN")
    tables = _tables_read(scan)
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
