"""AccessPolicy from policies/access.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml

from genai_platform.domain.agents import AccessPolicy


def load_access(path: Path) -> AccessPolicy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return AccessPolicy(
        {role: frozenset(domains) for role, domains in data["roles"].items()},
        {table.lower(): domain for table, domain in (data.get("tables") or {}).items()},
        frozenset(data.get("approvers", [])),
    )
