"""Slice 5a: how the gateway is wired by ENV. An unset ENV is never local: the development signing key
and the development login exist only when ENV is exactly `local`."""

from __future__ import annotations

import pytest

from genai_platform.application.ports import AuthenticationError
from genai_platform.composition.gateway import gateway_stack, identity_provider
from genai_platform.infrastructure.aws.identity import CognitoIdentity
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import InMemoryAuditLog


def test_an_unset_env_never_yields_the_development_signing_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("JWT_SIGNING_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="JWT_SIGNING_SECRET must be set"):
        identity_provider("local")
    with pytest.raises(RuntimeError, match="JWT_SIGNING_SECRET must be set"):
        gateway_stack("local", InMemoryAuditLog())


def test_explicit_local_gets_a_full_size_development_key_and_the_dev_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.delenv("JWT_SIGNING_SECRET", raising=False)
    stack = gateway_stack("local", InMemoryAuditLog())
    assert isinstance(stack.identity, LocalJwtIdentity) and stack.issuer is stack.identity
    assert stack.dev_users is not None and stack.dev_users["ana"] == ["employee"]
    token = stack.identity.issue("ana", ["employee"], ttl_seconds=60)
    assert stack.identity.authenticate(token).roles == frozenset({"employee"})


def test_a_configured_secret_is_used_as_given_and_must_be_long_enough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("JWT_SIGNING_SECRET", "too-short")
    with pytest.raises(ValueError, match="32 bytes"):
        identity_provider("local")
    monkeypatch.setenv("JWT_SIGNING_SECRET", "x" * 40)
    mine = identity_provider("local")
    monkeypatch.setenv("JWT_SIGNING_SECRET", "y" * 40)
    other = identity_provider("local")
    assert isinstance(mine, LocalJwtIdentity) and isinstance(other, LocalJwtIdentity)
    with pytest.raises(AuthenticationError):
        other.authenticate(mine.issue("ana", [], ttl_seconds=60))


def test_aws_uses_the_cognito_pool_and_has_no_development_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENV", "aws")
    for name in ("COGNITO_REGION", "COGNITO_USER_POOL_ID", "COGNITO_CLIENT_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(KeyError):
        identity_provider("aws")
    monkeypatch.setenv("COGNITO_REGION", "us-east-1")
    monkeypatch.setenv("COGNITO_USER_POOL_ID", "us-east-1_Example")
    monkeypatch.setenv("COGNITO_CLIENT_ID", "client")
    assert isinstance(identity_provider("aws"), CognitoIdentity)
