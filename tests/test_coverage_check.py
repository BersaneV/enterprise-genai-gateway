"""The coverage map is the project's oracle: these tests prove it bites."""

from pathlib import Path

import pytest

from coverage_check import EXPECTED, SKILLS_PER_TASK, check

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = {"E": "`tests/test_coverage_check.py`", "I": "`infra/app.py`", "D": "`README.md`"}


def _row(sid: str, level: str = "E", status: str = "done", evidence: str | None = None) -> str:
    ev = EVIDENCE[level] if evidence is None else evidence
    return f"| {sid} | skill | {level} | 1 | {status} | {ev} |"


def _table(rows: list[str]) -> str:
    header = ["| ID | Skill | Level | Slice | Status | Evidence |", "|---|---|---|---|---|---|"]
    return "\n".join([*header, *rows])


def _all_done() -> list[str]:
    return [_row(sid) for sid in EXPECTED]


def test_guide_has_20_tasks_and_98_skills() -> None:
    assert len(SKILLS_PER_TASK) == 20
    assert len(EXPECTED) == 98
    assert len(set(EXPECTED)) == 98


def test_real_coverage_map_is_valid() -> None:
    text = (ROOT / "docs" / "coverage.md").read_text(encoding="utf-8")
    assert check(text, ROOT) == []


def test_complete_map_passes_strict() -> None:
    assert check(_table(_all_done()), ROOT, strict=True) == []


def test_missing_skill_fails() -> None:
    rows = [r for r in _all_done() if not r.startswith("| 4.3.6 ")]
    assert check(_table(rows), ROOT) == ["4.3.6: missing from coverage map"]


def test_duplicate_skill_fails() -> None:
    errors = check(_table([*_all_done(), _row("1.1.1")]), ROOT)
    assert any("1.1.1: duplicated" in e for e in errors)


def test_unknown_skill_fails() -> None:
    errors = check(_table([*_all_done(), _row("9.9.9")]), ROOT)
    assert "9.9.9: not a skill of the exam guide" in errors


def test_planned_fails_only_in_strict_mode() -> None:
    rows = [*_all_done()[1:], _row("1.1.1", status="planned", evidence="")]
    assert check(_table(rows), ROOT) == []
    assert check(_table(rows), ROOT, strict=True) == ["1.1.1: still planned"]


@pytest.mark.parametrize(
    ("level", "evidence", "expected"),
    [
        ("E", "", "1.1.1: done without evidence"),
        ("E", "`tests/test_missing.py`", "1.1.1: evidence not found: tests/test_missing.py"),
        ("E", "`README.md`", "1.1.1: level E needs a test as evidence"),
        ("I", "`README.md`", "1.1.1: level I needs an infra/ file as evidence"),
        ("D", "`infra/app.py`", "1.1.1: level D needs a docs/ file as evidence"),
        (
            "E",
            "`/etc/hosts` `tests/test_coverage_check.py`",
            "1.1.1: evidence must be a relative path inside the repository: /etc/hosts",
        ),
        (
            "E",
            "`tests/../README.md` `tests/test_coverage_check.py`",
            "1.1.1: evidence must be a relative path inside the repository: tests/../README.md",
        ),
        ("E", "`tests` `tests/test_coverage_check.py`", "1.1.1: evidence must be a file: tests"),
    ],
)
def test_done_needs_matching_evidence(level: str, evidence: str, expected: str) -> None:
    rows = [*_all_done()[1:], _row("1.1.1", level=level, evidence=evidence)]
    assert expected in check(_table(rows), ROOT)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("| 1.1.1 | skill | X | 1 | done | `README.md` |", "1.1.1: invalid level 'X'"),
        ("| 1.1.1 | skill | E | 11 | planned |  |", "1.1.1: invalid slice '11'"),
        ("| 1.1.1 | skill | E | 1 | wip |  |", "1.1.1: invalid status 'wip'"),
        ("| 1.1.1 | a | b | E | 1 | planned |  |", "line 3: 1.1.1 has 7 columns, expected 6"),
    ],
)
def test_malformed_rows_fail(row: str, expected: str) -> None:
    errors = check(_table([row, *_all_done()[1:]]), ROOT)
    assert expected in errors
