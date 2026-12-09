"""Composition of the gateway: identity, model catalog, providers, quota and metrics. ENV=local
(Ollama, a catalog file, local JWTs) or ENV=aws (Bedrock, AppConfig, Cognito, DynamoDB)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import boto3
import yaml
from botocore.config import Config

from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ports import (
    AuditLog,
    IdentityProvider,
    MetricsStore,
    ModelCatalog,
    ProviderRegistry,
    QuotaStore,
    TokenIssuer,
)
from genai_platform.composition.agents import secret
from genai_platform.infrastructure.aws.appconfig import AppConfigCatalog
from genai_platform.infrastructure.aws.bedrock import BedrockProviders
from genai_platform.infrastructure.aws.identity import CognitoIdentity
from genai_platform.infrastructure.aws.quota import DynamoQuotaStore
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.infrastructure.local.clock import SystemClock
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.metrics import InMemoryMetrics
from genai_platform.infrastructure.local.providers import OllamaProviders
from genai_platform.infrastructure.local.quota import InMemoryQuotaStore

ROOT = Path(__file__).resolve().parents[3]
MODELS_FILE = Path(os.environ.get("MODELS_FILE", ROOT / "policies" / "models.yaml"))
IDENTITY_FILE = Path(os.environ.get("IDENTITY_FILE", ROOT / "policies" / "identity.yaml"))


@dataclass(frozen=True)
class GatewayStack:
    gateway: ModelGateway
    identity: IdentityProvider
    metrics: MetricsStore
    issuer: TokenIssuer | None  # development logins: ENV=local only
    dev_users: Mapping[str, Sequence[str]] | None


def catalog_and_providers(env: str) -> tuple[ModelCatalog, ProviderRegistry]:
    if env == "local":
        providers = OllamaProviders(
            os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
            timeout=float(os.environ.get("LLM_TIMEOUT_SECONDS", "120")),
        )
        return FileModelCatalog(MODELS_FILE), providers
    # The gateway enforces its own deadline and retries, so botocore makes a single attempt.
    runtime = boto3.client("bedrock-runtime", config=Config(retries={"total_max_attempts": 1}))
    catalog = AppConfigCatalog(
        boto3.client("appconfigdata"),
        application=os.environ["APPCONFIG_APPLICATION"],
        environment=os.environ["APPCONFIG_ENVIRONMENT"],
        profile=os.environ["APPCONFIG_PROFILE"],
        poll_seconds=int(os.environ.get("APPCONFIG_POLL_SECONDS", "30")),
    )
    prefix = os.environ.get("BEDROCK_INFERENCE_PROFILE_PREFIX") or None
    return catalog, BedrockProviders(runtime, inference_profile_prefix=prefix)


def identity_provider(env: str) -> IdentityProvider:
    """Local: HS256 JWTs signed with `JWT_SIGNING_SECRET`, whose development value exists only when
    ENV is explicitly `local` (an unset ENV is not local). AWS: the Cognito pool's keys (JWKS)."""
    if env == "local":
        key = secret("JWT_SIGNING_SECRET", env)
        if not os.environ.get("JWT_SIGNING_SECRET"):  # the development value, widened to a full key
            key = hashlib.sha256(key).digest()
        return LocalJwtIdentity(key, audience=os.environ.get("JWT_AUDIENCE", "genai-gateway"))
    return CognitoIdentity(
        region=os.environ["COGNITO_REGION"],
        user_pool_id=os.environ["COGNITO_USER_POOL_ID"],
        client_id=os.environ["COGNITO_CLIENT_ID"],
    )


def quota_store(env: str) -> QuotaStore:
    if env == "local":
        return InMemoryQuotaStore()
    return DynamoQuotaStore(boto3.client("dynamodb"), os.environ["QUOTA_TABLE"])


def gateway_stack(env: str, audit: AuditLog) -> GatewayStack:
    catalog, providers = catalog_and_providers(env)
    identity, metrics = identity_provider(env), InMemoryMetrics()
    gateway = ModelGateway(
        catalog=catalog, providers=providers, quota=quota_store(env), metrics=metrics,
        clock=SystemClock(), audit=audit,
    )  # fmt: skip
    # The development login mints tokens for anyone listed: it exists only when ENV is exactly
    # `local` (the secret() rule again: an unset ENV is not local).
    local_login = env == "local" and os.environ.get("ENV") == "local"
    issuer = identity if local_login and isinstance(identity, LocalJwtIdentity) else None
    users = _dev_users() if issuer else None
    return GatewayStack(gateway, identity, metrics, issuer, users)


def _dev_users() -> dict[str, list[str]]:
    data = yaml.safe_load(IDENTITY_FILE.read_text(encoding="utf-8"))
    return {name: [str(r) for r in roles] for name, roles in (data.get("users") or {}).items()}
