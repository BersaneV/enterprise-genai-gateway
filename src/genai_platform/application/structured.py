"""Pulling one JSON object out of a model reply."""

from __future__ import annotations

import json
import re


def parse_json_object(raw: str) -> object:
    """The first {...} block of the reply parsed as JSON; the raw text when there is none (so that
    schema validation reports it instead of the caller crashing)."""
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    try:
        return json.loads(match.group(0)) if match else raw
    except json.JSONDecodeError:
        return raw
