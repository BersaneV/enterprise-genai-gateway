"""Checks the local prerequisites: compose, Colima disk, Ollama and the pinned models.

Usage: doctor.py [--update-lock]. The lock file pins each Ollama model to the digest that was
evaluated; `--update-lock` rewrites it from the models currently pulled (review the diff).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

LOCK = Path(__file__).with_name("ollama-models.lock")
MIN_FREE_GB = 8.0
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")


def read_lock(text: str) -> dict[str, str]:
    pairs = (line.split() for line in text.splitlines() if line.strip() and line[0] != "#")
    return {name: digest for name, digest in pairs}


def model_problems(found: dict[str, str], expected: dict[str, str]) -> list[str]:
    problems = []
    for name, digest in expected.items():
        if name not in found:
            problems.append(f"model {name} missing (run `make models`)")
        elif found[name] != digest:
            problems.append(f"model {name} digest {found[name][:12]} != pinned {digest[:12]}")
    return problems


def _run(cmd: list[str]) -> str | None:
    if shutil.which(cmd[0]) is None:
        return None
    done = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)  # noqa: S603
    return done.stdout if done.returncode == 0 else None


def compose() -> str | None:
    if _run(["docker", "compose", "version"]):
        return "docker compose"
    return "docker-compose" if _run(["docker-compose", "version"]) else None


def colima_free_gb() -> float | None:
    """None when Colima is not installed; RuntimeError when it is installed but cannot be read."""
    if shutil.which("colima") is None:
        return None
    out = _run(["colima", "ssh", "--", "df", "-k", "/var/lib/docker"])
    try:
        return int((out or "").splitlines()[-1].split()[3]) / 1024**2
    except (IndexError, ValueError) as error:
        raise RuntimeError("`colima ssh -- df` failed; is Colima running?") from error


def ollama_models() -> dict[str, str]:
    with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=5) as response:  # noqa: S310
        return {m["name"]: m["digest"] for m in json.load(response)["models"]}


def main(argv: list[str]) -> int:
    if "--update-lock" in argv:
        found = ollama_models()
        lines = [f"{name} {found[name]}" for name in read_lock(LOCK.read_text(encoding="utf-8"))]
        LOCK.write_text("# model digest (sha256), written by doctor.py --update-lock\n"
                        + "\n".join(lines) + "\n", encoding="utf-8")  # fmt: skip
        return 0
    problems: list[str] = []
    cmd = compose()
    print(f"compose: {cmd or 'MISSING'}")
    if cmd is None:
        problems.append("install the docker compose plugin or docker-compose")
    try:
        free = colima_free_gb()
        shown = "n/a (Colima not installed)" if free is None else f"{free:.1f} GB"
        print(f"colima disk free: {shown}")
        if free is not None and free < MIN_FREE_GB:
            problems.append(f"Colima disk has {free:.1f} GB free, need {MIN_FREE_GB:.0f} GB")
    except RuntimeError as error:
        problems.append(str(error))
    try:
        found = ollama_models()
        print(f"ollama: up at {OLLAMA}, {len(found)} model(s)")
        problems += model_problems(found, read_lock(LOCK.read_text(encoding="utf-8")))
    except OSError as error:
        problems.append(f"Ollama not answering at {OLLAMA}: {error}")
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    print("doctor: OK" if not problems else f"doctor: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
