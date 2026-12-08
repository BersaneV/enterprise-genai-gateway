"""Checks docs/coverage.md against the skill list of the AWS AIP-C01 exam guide.

Every skill of the guide must appear exactly once. A skill marked `done` must point to
evidence that exists: a test for level E (runs locally), an infra/ file for level I
(infrastructure as code), a docs/ file for level D (documented decision).
`--strict` additionally fails while any skill is still `planned` (final project gate).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# Skills per task in the official guide: 5 domains, 20 tasks, 98 skills. Read on 2026-12-08 from
# https://docs.aws.amazon.com/aws-certification/latest/ai-professional-01/ (domain 1-5 pages).
SKILLS_PER_TASK: dict[str, int] = {
    "1.1": 3, "1.2": 4, "1.3": 4, "1.4": 5, "1.5": 6, "1.6": 6,
    "2.1": 7, "2.2": 3, "2.3": 5, "2.4": 4, "2.5": 6,
    "3.1": 5, "3.2": 3, "3.3": 4, "3.4": 3,
    "4.1": 4, "4.2": 6, "4.3": 6,
    "5.1": 9, "5.2": 5,
}  # fmt: skip
EXPECTED: tuple[str, ...] = tuple(
    f"{task}.{n}" for task, count in SKILLS_PER_TASK.items() for n in range(1, count + 1)
)
LEVELS = frozenset({"E", "I", "D"})
STATUSES = frozenset({"planned", "done"})
LAST_SLICE = 10
COLUMNS = 6  # ID | Skill | Level | Slice | Status | Evidence
_ROW = re.compile(r"^\|\s*(\d+\.\d+\.\d+)\s*\|")
_PATH = re.compile(r"`([^`]+)`")


def _is_test(path: str) -> bool:
    p = Path(path)
    return "tests" in p.parts or p.name.startswith("test_") or ".test." in p.name


def _path_error(sid: str, path: str, root: Path) -> str:
    p = Path(path)
    if p.is_absolute() or ".." in p.parts:
        return f"{sid}: evidence must be a relative path inside the repository: {path}"
    if not (root / p).exists():
        return f"{sid}: evidence not found: {path}"
    if not (root / p).is_file():
        return f"{sid}: evidence must be a file: {path}"
    return ""


def _evidence_errors(sid: str, level: str, paths: list[str], root: Path) -> list[str]:
    if not paths:
        return [f"{sid}: done without evidence"]
    errors = [_path_error(sid, p, root) for p in paths]
    errors = [e for e in errors if e]
    if level == "E" and not any(_is_test(p) for p in paths):
        errors.append(f"{sid}: level E needs a test as evidence")
    if level == "I" and not any(p.startswith("infra/") for p in paths):
        errors.append(f"{sid}: level I needs an infra/ file as evidence")
    if level == "D" and not any(p.startswith("docs/") for p in paths):
        errors.append(f"{sid}: level D needs a docs/ file as evidence")
    return errors


def check(markdown: str, root: Path, *, strict: bool = False) -> list[str]:
    """Return every problem found; an empty list means the coverage map is valid."""
    expected = set(EXPECTED)
    seen: dict[str, int] = {}
    errors: list[str] = []
    for lineno, line in enumerate(markdown.splitlines(), start=1):
        match = _ROW.match(line)
        if not match:
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        sid = match.group(1)
        if len(cells) != COLUMNS:
            errors.append(f"line {lineno}: {sid} has {len(cells)} columns, expected {COLUMNS}")
            continue
        _, _, level, slice_no, status, evidence = cells
        if sid in seen:
            errors.append(f"{sid}: duplicated (lines {seen[sid]} and {lineno})")
            continue
        seen[sid] = lineno
        if sid not in expected:
            errors.append(f"{sid}: not a skill of the exam guide")
        if level not in LEVELS:
            errors.append(f"{sid}: invalid level {level!r}")
        if not slice_no.isdigit() or int(slice_no) > LAST_SLICE:
            errors.append(f"{sid}: invalid slice {slice_no!r}")
        if status not in STATUSES:
            errors.append(f"{sid}: invalid status {status!r}")
        elif status == "done":
            errors.extend(_evidence_errors(sid, level, _PATH.findall(evidence), root))
        elif strict:
            errors.append(f"{sid}: still planned")
    errors.extend(f"{sid}: missing from coverage map" for sid in EXPECTED if sid not in seen)
    return errors


def main(argv: list[str]) -> int:
    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "coverage.md").read_text(encoding="utf-8")
    errors = check(text, root, strict="--strict" in argv)
    for error in errors:
        print(error, file=sys.stderr)
    done = len(re.findall(r"^\|\s*\d+\.\d+\.\d+\s*\|.*\|\s*done\s*\|", text, flags=re.M))
    print(f"coverage: {done}/{len(EXPECTED)} skills done, {len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
