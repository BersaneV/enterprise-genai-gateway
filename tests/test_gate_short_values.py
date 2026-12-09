# ruff: noqa: PT018, E501
"""Slice 4 review: a short argument can still be PII; the gate masks it (arguments, trail, audit)."""

from __future__ import annotations

import pytest
from doubles_agents import SECRET, engine

from genai_platform.application.agents import ToolGate
from genai_platform.infrastructure.local.memory import InMemoryAuditLog


@pytest.mark.parametrize(
    ("value", "placeholder"),
    [("123-45-6789", "<SSN>"), ("a@b.co", "<EMAIL>"), ("+1 202 5550", "<PHONE>")],
)
def test_short_pii_is_masked_everywhere_it_could_leak(value: str, placeholder: str) -> None:
    audit = InMemoryAuditLog()
    gate = ToolGate(guardrails=engine(), audit=audit, secret=SECRET)
    decision = gate.before("r", "researcher", "search_documents", {"query": value, "top_k": 3})
    assert decision.action == "allow" and decision.arguments == {"query": placeholder, "top_k": 3}
    gate.after("r", "researcher", "search_documents", decision.arguments, "ok", ok=True)
    assert value not in str(gate.trail("r")) and value not in str(audit.find("r"))


def test_short_harmless_values_pass_unchanged() -> None:
    gate = ToolGate(guardrails=engine(), audit=InMemoryAuditLog(), secret=SECRET)
    args = {"severity": "high", "n": "3"}
    assert gate.before("r", "supervisor", "other_tool", args).arguments == args
