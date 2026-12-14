import signal
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import mutation_proof as proof
import pytest


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("assert True", "assert False", "red"),
        ("assert False", "assert 0", "ERROR"),
        ("assert True", "raise RuntimeError", "red"),
        ("assert True", "import pytest; pytest.skip()", "ERROR"),
        ("assert True", "syntax error", "ERROR"),
        ("pass", "pass  # unchanged", "SURVIVED"),
        ("return 1", "assert False", "ERROR"),
    ],
)
def test_only_new_test_failures_count_as_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: str, after: str, expected: str
) -> None:
    path = tmp_path / "test_probe.py"
    source = f"def test_probe():\n    {before}\n"
    if before == "return 1":
        source = (
            f"import pytest\n@pytest.fixture\ndef value():\n    {before}\n"
            "def test_probe(value): pass\n"
        )
    path.write_text(source)
    monkeypatch.setattr(proof, "ROOT", tmp_path)
    mutation = proof.Mutation("probe", path.name, before, after, path.name)
    assert proof.run(mutation)["result"] == expected
    assert path.read_text() == source


def test_missing_runner_is_a_command_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "probe.py"
    path.write_text("original")
    monkeypatch.setattr(proof, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "missing"))
    monkeypatch.setattr(
        proof, "MUTATIONS", [proof.Mutation("probe", path.name, "original", "changed", "test.py")]
    )
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    assert proof.main(["probe"]) == 1
    assert path.read_text() == "original"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("const a = ;", "ERROR"),
        ("import './missing-r4'", "ERROR"),
        ("import { test, expect } from 'vitest'; test('probe', () => expect(1).toBe(2))", "red"),
    ],
)
@pytest.mark.skipif(
    not (proof.ROOT / "apps/web/node_modules/.bin/vitest").exists(),
    reason="needs the front-end dependencies (npm ci in apps/web)",
)
def test_web_runner(source: str, expected: str) -> None:
    with TemporaryDirectory(dir=proof.ROOT / "apps/web/src") as directory:
        path = Path(directory) / "probe.test.ts"
        path.write_text(source)
        probe = proof.Mutation("web probe", "", "", "", str(path), web=True)
        assert proof._check(probe)[0] == expected
