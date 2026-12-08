"""The layer contract passes on the real code and fails on each planted violation."""

import ast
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
        ("domain", "presentation"),
        ("domain", "composition"),
        ("application", "composition"),
        ("presentation", "composition"),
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


def _plant(tmp_path: Path, relative: str, code: str) -> Path:
    src = tmp_path / "src"
    shutil.copytree(ROOT / "src", src)
    (src / "genai_platform" / relative).write_text(code, encoding="utf-8")
    return src


def test_loose_module_outside_the_layers_is_rejected(tmp_path: Path) -> None:
    result = _lint(_plant(tmp_path, "helpers.py", "X = 1\n"))
    assert result.returncode != 0
    assert "genai_platform.helpers" in result.stdout


@pytest.mark.parametrize("layer", ["domain", "application"])
@pytest.mark.parametrize("sdk", ["boto3", "sqlalchemy", "docling"])
def test_sdk_in_inner_layer_is_rejected(tmp_path: Path, layer: str, sdk: str) -> None:
    result = _lint(_plant(tmp_path, f"{layer}/planted.py", f"import {sdk}\n"))
    assert result.returncode != 0
    assert f"genai_platform.{layer}.planted -> {sdk}" in result.stdout


def _third_party_imports(package: Path) -> set[str]:
    found: set[str] = set()
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            found |= {
                n.split(".")[0]
                for n in names
                if n.split(".")[0] not in sys.stdlib_module_names | {"genai_platform"}
            }
    return found


def test_domain_imports_only_the_standard_library() -> None:
    assert _third_party_imports(ROOT / "src" / "genai_platform" / "domain") == set()


def test_domain_stdlib_check_bites(tmp_path: Path) -> None:
    src = _plant(tmp_path, "domain/planted.py", "import numpy\n")
    assert _third_party_imports(src / "genai_platform" / "domain") == {"numpy"}
