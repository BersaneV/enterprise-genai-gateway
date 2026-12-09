"""JSON Schema validation of structured model outputs (shared by the local and AWS engines)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import jsonschema


def validate_json(payload: object, schema: Mapping[str, Any]) -> list[str]:
    validator = jsonschema.Draft202012Validator(schema)
    return [
        f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message}"
        for e in validator.iter_errors(payload)
    ]
