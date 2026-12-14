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


def models_file() -> Path:
    """The catalog file; read from the environment on each call so a demo can point at a copy."""
    return Path(os.environ.get("MODELS_FILE", ROOT / "policies" / "models.yaml"))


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
        return FileModelCatalog(models_file()), providers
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
    caching = os.environ.get("BEDROCK_PROMPT_CACHING") == "1"
    return catalog, BedrockProviders(
        runtime, inference_profile_prefix=prefix, prompt_caching=caching
    )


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
    data = yaml.safe_load(
        Path(os.environ.get("IDENTITY_FILE", ROOT / "policies" / "identity.yaml")).read_text(
            encoding="utf-8"
        )
    )
    return {name: [str(r) for r in roles] for name, roles in (data.get("users") or {}).items()}


# --- commands: bench and demo (real Ollama, real index; see the Makefile) ---


def main(argv: list[str]) -> int:
    import shutil  # noqa: PLC0415
    import tempfile  # noqa: PLC0415

    from fastapi.testclient import TestClient  # noqa: PLC0415

    from genai_platform.application.benchmark import RunBenchmark  # noqa: PLC0415
    from genai_platform.composition import api  # noqa: PLC0415
    from genai_platform.composition.ingestion import build  # noqa: PLC0415
    from genai_platform.domain.identity import Principal  # noqa: PLC0415
    from genai_platform.presentation.cli.gateway import (  # noqa: PLC0415
        BenchSetup,
        bench_main,
        cache_demo,
        demo_main,
    )
    from genai_platform.presentation.cli.ingestion import load_golden  # noqa: PLC0415

    if not argv or argv[0] not in {"bench", "demo"}:
        print(
            "usage: python -m genai_platform.composition.gateway "
            "{bench GOLDEN [--models a,b] [--limit N] | demo}"
        )
        return 2
    env = os.environ.get("ENV", "local")
    if env != "local" or os.environ.get("ENV") != "local":
        raise SystemExit("bench and demo run models on this machine: set ENV=local")
    if argv[0] == "demo":
        scratch = Path(tempfile.mkdtemp(prefix="gateway-demo-"))
        copy = scratch / "models.yaml"
        shutil.copy(models_file(), copy)
        os.environ["MODELS_FILE"] = str(
            copy
        )  # the API reloads this copy; the policy file is not touched
        # A cache of its own for this run: what an earlier run answered is not what is shown.
        os.environ["CACHE_NAMESPACE"] = scratch.name + ":"
        client = TestClient(api.create())
        large = yaml.safe_load(copy.read_text(encoding="utf-8"))["routing"]["large"]
        return demo_main(client, copy) | cache_demo(client, large=large)
    adapters = build(env, Path(os.environ.get("CORPUS_DIR", "data/corpus")))
    s = api._build(env, adapters, os.environ.get("ANSWER_COLLECTION", api.DEFAULT_COLLECTION))
    catalog, providers = catalog_and_providers(env)
    metrics = InMemoryMetrics(window=1000)
    clock = SystemClock()
    gateway = ModelGateway(catalog=catalog, providers=providers, quota=InMemoryQuotaStore(),
                           metrics=metrics, clock=clock, audit=s.audit)  # fmt: skip
    # every model, no limits: the bench is a measurement, run by someone who may use them all
    everyone = Principal("bench", frozenset({"compliance-analyst"}))
    run = RunBenchmark(answers=s.answers, gateway=gateway, metrics=metrics, catalog=catalog,
                       clock=clock, principal=everyone)  # fmt: skip
    threshold = catalog.current().routing.complexity_threshold
    return bench_main(argv[1:], BenchSetup(run, threshold, load_golden))


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
