"""Slice 5a, AWS side of the gateway, with no AWS call: Cognito JWT verification against a JWKS
fixture, the AppConfig catalog through botocore's Stubber, the DynamoDB quota store under moto
and the cross-Region inference profile on the wire of a Bedrock Converse request."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import urllib.parse
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import boto3
import jwt
import pytest
import yaml
from botocore.awsrequest import AWSResponse
from botocore.response import StreamingBody
from botocore.stub import Stubber
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from moto import mock_aws

from genai_platform.application.ports import AuthenticationError, QuotaStore
from genai_platform.domain.answers import Message
from genai_platform.domain.models import CatalogError
from genai_platform.infrastructure.aws.appconfig import AppConfigCatalog
from genai_platform.infrastructure.aws.bedrock import (
    BedrockProviders,
    inference_profile_id,
)
from genai_platform.infrastructure.aws.identity import CognitoIdentity, _download
from genai_platform.infrastructure.aws.quota import DynamoQuotaStore
from genai_platform.infrastructure.local.quota import InMemoryQuotaStore

NOW = 1_800_000_000.0
POOL, REGION, CLIENT = "us-east-1_Example", "us-east-1", "app-client-1"
ISSUER = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL}"


# --- Cognito ---


class Pool:
    """A user pool: a signing key, its JWKS and a way to mint tokens like Cognito's."""

    def __init__(self, kid: str = "key-1") -> None:
        self.kid, self.key = kid, rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.fetches = 0

    def jwks(self) -> Mapping[str, Any]:
        self.fetches += 1
        public = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {"keys": [{**public, "kid": self.kid, "alg": "RS256", "use": "sig"}]}

    def token(self, use: str = "access", *, ttl: int = 3600, key: Any = None, **claims: Any) -> str:
        body = {
            "sub": "user-1",
            "iss": ISSUER,
            "token_use": use,
            "exp": NOW + ttl,
            "iat": NOW,
            "cognito:groups": ["compliance-analyst"],
        }
        body["client_id" if use == "access" else "aud"] = CLIENT
        body.update(claims)
        return jwt.encode(
            {k: v for k, v in body.items() if v is not None},
            key or self.key,
            "RS256",
            headers={"kid": self.kid},
        )


def identity(pool: Pool, now: list[float] | None = None, **kw: Any) -> CognitoIdentity:
    clock = now or [NOW]
    return CognitoIdentity(
        region=REGION,
        user_pool_id=POOL,
        client_id=CLIENT,
        fetch_jwks=pool.jwks,
        clock=lambda: clock[0],
        **kw,
    )


def test_an_access_token_of_the_pool_gives_the_groups_as_roles() -> None:
    pool = Pool()
    principal = identity(pool).authenticate(pool.token("access"))
    assert principal.subject == "user-1"
    assert principal.roles == frozenset({"compliance-analyst"})


def test_an_id_token_is_checked_on_its_audience() -> None:
    pool = Pool()
    assert identity(pool).authenticate(pool.token("id")).subject == "user-1"
    with pytest.raises(AuthenticationError, match="audience"):
        identity(pool).authenticate(pool.token("id", aud="another-client"))


@pytest.mark.parametrize(
    ("claims", "message"),
    [
        ({"client_id": "another-client"}, "audience"),
        ({"iss": "https://cognito-idp.us-east-1.amazonaws.com/other-pool"}, "invalid token"),
        ({"token_use": "refresh"}, "token_use"),
        ({"token_use": None}, "invalid token"),
    ],
)
def test_a_token_of_another_pool_client_or_kind_is_refused(
    claims: dict[str, Any], message: str
) -> None:
    pool = Pool()
    with pytest.raises(AuthenticationError, match=message):
        identity(pool).authenticate(pool.token(**claims))


def test_an_expired_token_is_refused_against_the_injected_clock() -> None:
    pool, now = Pool(), [NOW]
    token = pool.token(ttl=60)
    assert identity(pool, now).authenticate(token)
    now[0] = NOW + 60
    with pytest.raises(AuthenticationError, match="expired"):
        identity(pool, now).authenticate(token)


def test_a_token_signed_by_another_key_with_the_same_kid_is_refused() -> None:
    pool, impostor = Pool(), Pool()
    with pytest.raises(AuthenticationError, match="invalid token"):
        identity(pool).authenticate(impostor.token())


def test_the_public_key_used_as_an_hmac_secret_does_not_work() -> None:
    """The classic algorithm-confusion forgery: sign HS256 with the public key as the secret (built
    by hand, because PyJWT itself refuses to encode it)."""
    pool = Pool()
    pem = pool.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )

    def b64(data: bytes) -> bytes:
        return base64.urlsafe_b64encode(data).rstrip(b"=")

    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": pool.kid}).encode())
    claims = {
        "sub": "x",
        "iss": ISSUER,
        "token_use": "access",
        "client_id": CLIENT,
        "exp": NOW + 60,
    }
    body = b64(json.dumps(claims).encode())
    signature = b64(hmac.new(pem, head + b"." + body, hashlib.sha256).digest())
    with pytest.raises(AuthenticationError, match="RS256"):
        identity(pool).authenticate((head + b"." + body + b"." + signature).decode())


def test_keys_are_cached_and_a_rotated_key_is_picked_up_without_a_refetch_storm() -> None:
    pool, now = Pool(), [NOW]
    who = identity(pool, now)
    who.authenticate(pool.token())
    who.authenticate(pool.token())
    assert pool.fetches == 1, "the JWKS is cached"
    rotated = Pool("key-2")
    rotated.fetches = 0
    # a token signed by an unknown key id: the JWKS is refetched at most once a minute
    junk = rotated.token()
    for _ in range(5):
        with pytest.raises(AuthenticationError):
            who.authenticate(junk)
    assert pool.fetches == 1, "junk tokens cannot make the API hammer the JWKS endpoint"
    now[0] += 61
    with pytest.raises(AuthenticationError):
        who.authenticate(junk)
    assert pool.fetches == 2


def test_the_default_jwks_fetch_refuses_anything_but_https() -> None:
    with pytest.raises(ValueError, match="https"):
        _download("http://169.254.169.254/latest/meta-data")


# --- AppConfig ---

IDS: dict[str, Any] = {"application": "gateway", "environment": "prod", "profile": "models"}


def catalog_text(default: str = "small") -> bytes:
    return yaml.safe_dump(
        {
            "version": "1",
            "models": {"small": {"roles": ["*"]}, "large": {"roles": ["*"]}},
            "routing": {"default": default},
            "resilience": {},
            "limits": {},
        }
    ).encode()


def configuration(body: bytes, token: str = "t2", interval: int = 15) -> dict[str, Any]:  # noqa: S107
    return {
        "NextPollConfigurationToken": token,
        "NextPollIntervalInSeconds": interval,
        "ContentType": "application/x-yaml",
        "Configuration": StreamingBody(io.BytesIO(body), len(body)),
    }


def appconfig_client() -> Any:
    return boto3.client(
        "appconfigdata",
        region_name=REGION,
        aws_access_key_id="x",
        aws_secret_access_key="x",  # noqa: S106 - offline fake
    )


def start(stub: Stubber) -> None:
    stub.add_response(
        "start_configuration_session",
        {"InitialConfigurationToken": "t1"},
        {
            "ApplicationIdentifier": "gateway",
            "EnvironmentIdentifier": "prod",
            "ConfigurationProfileIdentifier": "models",
            "RequiredMinimumPollIntervalInSeconds": 30,
        },
    )


def test_the_catalog_comes_from_appconfig_and_follows_new_versions() -> None:
    client, now = appconfig_client(), [0.0]
    with Stubber(client) as stub:
        start(stub)
        stub.add_response(
            "get_latest_configuration",
            configuration(catalog_text("small"), "t2"),
            {"ConfigurationToken": "t1"},
        )
        stub.add_response(
            "get_latest_configuration", configuration(b"", "t3"), {"ConfigurationToken": "t2"}
        )  # unchanged
        stub.add_response(
            "get_latest_configuration",
            configuration(catalog_text("large"), "t4"),
            {"ConfigurationToken": "t3"},
        )
        catalog = AppConfigCatalog(client, **IDS, clock=lambda: now[0])
        assert catalog.current().routing.default == "small"
        now[0] = 14
        assert catalog.current().routing.default == "small", (
            "AppConfig is not polled before its interval"
        )
        now[0] = 15
        assert catalog.current().routing.default == "small", "an empty payload means unchanged"
        now[0] = 30
        assert catalog.current().routing.default == "large", (
            "a new version takes effect without a restart"
        )
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    "invalid",
    [
        b"models: {}",
        b"version: 2026-13-01",
        catalog_text().replace(b"routing:", b"routing:\n  cascade: null"),
    ],
)
def test_an_invalid_version_or_a_failed_poll_keeps_the_last_valid_catalog(invalid: bytes) -> None:
    client, now = appconfig_client(), [0.0]
    with Stubber(client) as stub:
        start(stub)
        stub.add_response(
            "get_latest_configuration",
            configuration(catalog_text("small"), "t2"),
            {"ConfigurationToken": "t1"},
        )
        stub.add_response(
            "get_latest_configuration",
            configuration(invalid, "t3"),
            {"ConfigurationToken": "t2"},
        )
        stub.add_client_error(
            "get_latest_configuration",
            "ThrottlingException",
            expected_params={"ConfigurationToken": "t3"},
        )
        catalog = AppConfigCatalog(client, **IDS, clock=lambda: now[0])
        assert catalog.current().routing.default == "small"
        now[0] = 15
        assert catalog.current().routing.default == "small", (
            "a version that does not validate is ignored"
        )
        now[0] = 60  # past the back-off that follows the rejected version
        assert catalog.current().routing.default == "small", "a failed poll keeps the catalog"
        stub.assert_no_pending_responses()


def test_the_first_catalog_must_load() -> None:
    client = appconfig_client()
    with Stubber(client) as stub:
        stub.add_client_error("start_configuration_session", "AccessDeniedException")
        with pytest.raises(CatalogError, match="no model catalog"):
            AppConfigCatalog(client, **IDS).current()


# --- the DynamoDB quota store ---


@pytest.fixture(params=["memory", "dynamodb"])
def store(request: pytest.FixtureRequest, aws_env: None) -> Any:
    if request.param == "memory":
        yield InMemoryQuotaStore()
        return
    with mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        client.create_table(
            TableName="quota",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
        )
        yield DynamoQuotaStore(client, "quota")


def test_quota_stores_count_per_key_and_window(store: QuotaStore) -> None:
    t = 1_800_000_000.0
    assert store.used("tokens:ana", window_seconds=60, now=t) == 0
    assert store.add("tokens:ana", 40, window_seconds=60, now=t) == 40
    assert store.add("tokens:ana", 5, window_seconds=60, now=t + 59) == 45
    assert store.used("tokens:ana", window_seconds=60, now=t + 30) == 45
    assert store.used("tokens:bia", window_seconds=60, now=t) == 0, "another key"
    assert store.used("tokens:ana", window_seconds=3600, now=t) == 0, "another window length"
    assert store.used("tokens:ana", window_seconds=60, now=t + 60) == 0, (
        "the next window starts at 0"
    )
    assert store.add("tokens:ana", 7, window_seconds=60, now=t + 60) == 7


def test_quota_stores_are_atomic_under_concurrency(store: QuotaStore) -> None:
    if isinstance(store, DynamoQuotaStore):
        # DynamoDB's ADD is atomic by contract; moto's in-memory table is not safe for parallel
        # writers, so a race here would test the simulator, not the adapter.
        pytest.skip("atomicity is DynamoDB's guarantee (ADD); moto cannot prove it")
    t = 1_800_000_000.0
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: store.add("requests:ana", 1, window_seconds=60, now=t), range(40)))
    assert store.used("requests:ana", window_seconds=60, now=t) == 40


# --- cross-Region inference profiles ---


@pytest.mark.parametrize(
    ("model", "prefix", "expected"),
    [
        ("amazon.nova-lite-v1:0", "us", "us.amazon.nova-lite-v1:0"),
        (
            "anthropic.claude-haiku-4-5-20251001-v1:0",
            "eu",
            "eu.anthropic.claude-haiku-4-5-20251001-v1:0",
        ),
        ("amazon.nova-lite-v1:0", "global", "global.amazon.nova-lite-v1:0"),
        ("us.amazon.nova-lite-v1:0", "us", "us.amazon.nova-lite-v1:0"),  # already a profile
        (
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.x",
            "us",
            "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.x",
        ),
    ],
)
def test_the_inference_profile_id_adds_the_geography(
    model: str, prefix: str, expected: str
) -> None:
    assert inference_profile_id(model, prefix) == expected


def test_an_unknown_geography_is_refused() -> None:
    with pytest.raises(ValueError, match="prefix"):
        inference_profile_id("amazon.nova-lite-v1:0", "moon")


def converse_wire(client: Any, seen: list[str]) -> None:
    def handler(request: Any, **_: Any) -> AWSResponse:
        seen.append(urllib.parse.unquote(request.url))
        body = {
            "output": {"message": {"role": "assistant", "content": [{"text": "ok"}]}},
            "stopReason": "end_turn",
            "usage": {"inputTokens": 3, "outputTokens": 1, "totalTokens": 4},
            "metrics": {"latencyMs": 1},
        }

        class Raw:
            def stream(self, **_: Any) -> Any:
                yield json.dumps(body).encode()

            def read(self, *_: Any, **__: Any) -> bytes:
                return json.dumps(body).encode()

        return AWSResponse(request.url, 200, {"content-type": "application/json"}, Raw())

    client.meta.events.register("before-send.bedrock-runtime.Converse", handler)


def test_the_request_goes_to_the_cross_region_inference_profile_on_the_wire(aws_env: None) -> None:
    client = boto3.client("bedrock-runtime", region_name="us-east-1")
    seen: list[str] = []
    converse_wire(client, seen)
    providers = BedrockProviders(client, inference_profile_prefix="us")
    done = providers.provider("amazon.nova-lite-v1:0").complete(
        [Message("user", "hi")], system="s", max_tokens=8
    )
    assert done.text == "ok"
    assert seen[0].endswith("/model/us.amazon.nova-lite-v1:0/converse")
    plain = BedrockProviders(client).provider("amazon.nova-lite-v1:0")
    plain.complete([Message("user", "hi")], system="s", max_tokens=8)
    assert seen[1].endswith("/model/amazon.nova-lite-v1:0/converse")
    assert providers.provider("amazon.nova-lite-v1:0") is providers.provider(
        "amazon.nova-lite-v1:0"
    )


Factory = Callable[[], Any]
