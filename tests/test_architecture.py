"""The layer contract passes on the real code and fails on each planted violation."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LINT_IMPORTS = str(Path(sys.executable).parent / "lint-imports")


def _lint(src: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [LINT_IMPORTS, "--config", str(ROOT / "pyproject.toml"), "--no-cache"],
        cwd=ROOT,
        env={"PYTHONPATH": str(src), "PATH": str(Path(sys.executable).parent)},
        capture_output=True,
        text=True,
        check=False,
    )


def test_real_code_respects_layers() -> None:
    result = _lint(ROOT / "src")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("importer", "imported"),
    [
        ("domain", "application"),
        ("domain", "infrastructure"),
        ("application", "infrastructure"),
        ("application", "presentation"),
        ("presentation", "infrastructure"),
        ("infrastructure", "presentation"),
        ("infrastructure", "composition"),
    ],
)
def test_planted_violation_is_rejected(tmp_path: Path, importer: str, imported: str) -> None:
    src = tmp_path / "src"
    shutil.copytree(ROOT / "src", src)
    (src / "genai_platform" / importer / "planted.py").write_text(
        f"import genai_platform.{imported}\n", encoding="utf-8"
    )
    result = _lint(src)
    assert result.returncode != 0
    assert f"genai_platform.{importer}.planted -> genai_platform.{imported}" in result.stdout
