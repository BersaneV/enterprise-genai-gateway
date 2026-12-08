"""PromptRegistry on versioned YAML files (prompts/<name>.yaml), governed by CODEOWNERS review.

Each file lists versions; only `approved` ones are served, the highest semantic version by default.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from genai_platform.domain.answers import PromptTemplate


def _semver(version: str) -> tuple[int, ...]:
    return tuple(int(p) for p in version.split("."))


class YamlPromptRegistry:
    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _versions(self, name: str) -> list[dict[str, Any]]:
        path = self._dir / f"{name}.yaml"
        if not path.is_file() or path.parent != self._dir:
            raise KeyError(f"no prompt named {name!r}")
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or data.get("name") != name:
            raise ValueError(f"{path}: 'name' must be {name!r}")
        return [v for v in data.get("versions", []) if v.get("status") == "approved"]

    def get(self, name: str, version: str | None = None) -> PromptTemplate:
        approved = self._versions(name)
        if version is not None:
            approved = [v for v in approved if str(v["version"]) == version]
        if not approved:
            raise KeyError(f"no approved version of {name!r}" + (f" {version}" if version else ""))
        chosen = max(approved, key=lambda v: _semver(str(v["version"])))
        return PromptTemplate(
            name=name,
            version=str(chosen["version"]),
            system=str(chosen["system"]).strip(),
            template=str(chosen["template"]),
            approved_by=str(chosen.get("approved_by", "")),
            variables=tuple(chosen.get("variables", ())),
        )
