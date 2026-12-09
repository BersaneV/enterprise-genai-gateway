# ruff: noqa: E501
"""Slice 4 review: the approval and webhook secrets have a public development value; it must exist
only when ENV is explicitly `local` (an unset ENV is not local, as for the reader role's password)."""

from __future__ import annotations

import pytest

from genai_platform.composition.agents import secret


@pytest.mark.parametrize("name", ["APPROVAL_SECRET", "LEGACY_WEBHOOK_SECRET"])
def test_an_unset_env_never_yields_the_development_secret(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("ENV", raising=False)
    for env in ("local", "aws"):
        with pytest.raises(RuntimeError, match=name):
            secret(name, env)
    monkeypatch.setenv("ENV", "aws")
    with pytest.raises(RuntimeError, match=name):
        secret(name, "local")


def test_the_development_secret_needs_env_local_and_an_operator_secret_always_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("APPROVAL_SECRET", raising=False)
    monkeypatch.setenv("ENV", "local")
    assert secret("APPROVAL_SECRET", "local") == b"local-approval_secret"
    monkeypatch.setenv("APPROVAL_SECRET", "operator-chosen")
    monkeypatch.delenv("ENV")
    assert secret("APPROVAL_SECRET", "aws") == b"operator-chosen"
