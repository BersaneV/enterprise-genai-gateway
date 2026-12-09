# ruff: noqa: PT018
"""Slice 4 review: the API refuses limits the chosen mode would silently ignore."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from doubles_agents import FakeRuntime
from fastapi.testclient import TestClient

from genai_platform.application.reviews import ReviewService
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.presentation.api.app import create_app


def _client() -> TestClient:
    audit = InMemoryAuditLog()
    service = ReviewService(runtime=FakeRuntime(), audit=audit)
    stub: Any = SimpleNamespace()
    app = create_app(answers=stub, ingest=stub, audit=audit, reviews=service)
    return TestClient(app)


@pytest.mark.parametrize(
    ("mode", "limits"),
    [
        ("graph", {"turns": 3}),
        ("graph", {"total_tokens": 5000}),
        ("graph", {"handoffs": 2}),
        ("swarm", {"turns": 3}),
        ("swarm", {"total_tokens": 5000}),
        ("supervisor", {"nodes": 2}),
        ("supervisor", {"handoffs": 2}),
    ],
)
def test_a_limit_the_mode_does_not_enforce_is_a_422(mode: str, limits: dict[str, Any]) -> None:
    response = _client().post("/v1/reviews", json={"question": "q", "mode": mode, "limits": limits})
    assert response.status_code == 422 and "not enforced" in response.text


@pytest.mark.parametrize(
    ("mode", "limits"),
    [
        ("supervisor", {"turns": 3, "total_tokens": 5000, "timeout_seconds": 30}),
        ("graph", {"nodes": 2, "timeout_seconds": 30}),
        ("swarm", {"nodes": 4, "handoffs": 2, "timeout_seconds": 30}),
        ("graph", {}),
    ],
)
def test_the_limits_a_mode_enforces_are_accepted(mode: str, limits: dict[str, Any]) -> None:
    response = _client().post("/v1/reviews", json={"question": "q", "mode": mode, "limits": limits})
    assert response.status_code == 202
