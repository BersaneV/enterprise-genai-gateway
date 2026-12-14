"""Slice 5a, round 1 of the independent review: the rules whose mutation survived or whose behaviour
was untested (dev-login gate, atomic token reservation, billing of a closed stream, JWKS failures
and rotation, explicit-model cascade, the equality edges of the quota and the complexity threshold)."""

from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from doubles_gateway import FakeClock, FakeProvider, FakeProviders, catalog_file, make_gateway
from fastapi.testclient import TestClient
from test_gateway_auth_routes import _plain_parts
from test_gateway_aws_adapters import NOW, Pool

from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ports import (
    AuthenticationError,
    IdentityUnavailableError,
    QuotaExceededError,
)
from genai_platform.composition.gateway import gateway_stack
from genai_platform.domain.answers import Message, estimate_tokens
from genai_platform.domain.identity import Principal
from genai_platform.domain.resilience import BreakerState
from genai_platform.domain.routing import complexity_score
from genai_platform.infrastructure.aws.identity import CognitoIdentity
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.metrics import InMemoryMetrics
from genai_platform.infrastructure.local.quota import InMemoryQuotaStore
from genai_platform.presentation.api.app import create_app

ANA = Principal("ana", frozenset({"employee"}))
ASK = [Message("user", "What is the lockout rule?")]
KEY = "tokens:ana"


# --- 1. the development login exists only when ENV is exactly `local` --------------------------------


@pytest.mark.parametrize("env", [None, "staging", "LOCAL", "aws", ""])
def test_the_dev_login_never_exists_unless_env_is_exactly_local(env: str | None, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    if env is None:
        monkeypatch.delenv("ENV", raising=False)
    else:
        monkeypatch.setenv("ENV", env)
    monkeypatch.setenv(
        "JWT_SIGNING_SECRET", "s" * 40
    )  # a configured key: the secret rule lets it pass
    stack = gateway_stack("local", InMemoryAuditLog())
    assert stack.issuer is None and stack.dev_users is None
    answers, ingest = _plain_parts()
    app = create_app(answers=answers, ingest=ingest, identity=stack.identity, issuer=stack.issuer, dev_users=stack.dev_users)  # fmt: skip
    assert TestClient(app).post("/v1/auth/dev-token", json={"username": "ana"}).status_code == 404


# --- 4 and 5. token reservation and a closed stream -------------------------------------------------


def build(tmp_path: Path, **sections: Any) -> tuple[ModelGateway, InMemoryQuotaStore, InMemoryMetrics, FakeClock]:  # fmt: skip
    clock, quota, metrics = FakeClock(), InMemoryQuotaStore(), InMemoryMetrics()
    path = catalog_file(tmp_path / "models.yaml", **sections)
    providers = FakeProviders(
        {n: FakeProvider(n, tokens=(60, 50)) for n in ("small", "large", "backup")}
    )
    gateway = ModelGateway(catalog=FileModelCatalog(path), providers=providers, quota=quota, metrics=metrics, clock=clock)  # fmt: skip
    return gateway, quota, metrics, clock


def used(quota: InMemoryQuotaStore, clock: FakeClock, window: int = 3600) -> int:
    return quota.used(KEY, window_seconds=window, now=clock.now())


def test_parallel_requests_cannot_all_pass_on_the_same_stale_quota_total(tmp_path: Path) -> None:
    gateway, quota, _, clock = build(
        tmp_path, limits={"tokens": {"amount": 1000, "window_seconds": 3600}}
    )
    calls, refused = [], []

    def admit(_: int) -> None:
        try:
            calls.append(gateway.open(ANA, "q one two"))
        except QuotaExceededError:
            refused.append(1)

    with ThreadPoolExecutor(16) as pool:
        list(pool.map(admit, range(40)))
    # each request reserves 515 tokens: the third one finds 1030 >= 1000 already counted
    assert len(calls) == 2 and len(refused) == 38
    for call in calls:
        call.complete(ASK, system="s", max_tokens=8)  # 110 tokens each
        call.close()
    assert used(quota, clock) == 220, (
        "reservations were settled and released, refusals left nothing behind"
    )


def test_a_request_that_fails_releases_its_whole_reservation(tmp_path: Path) -> None:
    gateway, quota, _, clock = build(
        tmp_path, limits={"tokens": {"amount": 1000, "window_seconds": 3600}}
    )
    call = gateway.open(ANA, "q one two")
    assert used(quota, clock) == 515
    call.close()
    assert used(quota, clock) == 0


def test_the_overrun_of_an_admitted_request_is_billed_in_full(tmp_path: Path) -> None:
    gateway, quota, _, clock = build(
        tmp_path, limits={"tokens": {"amount": 100, "window_seconds": 3600}}
    )
    call = gateway.open(ANA, "q one two")
    for _ in range(10):  # 1100 tokens against a 515 reservation
        call.complete(ASK, system="s", max_tokens=8)
    call.close()
    assert used(quota, clock) == 1100


def test_a_stream_closed_by_the_client_is_billed_for_what_was_delivered(tmp_path: Path) -> None:
    gateway, quota, metrics, clock = build(
        tmp_path, limits={"tokens": {"amount": 100000, "window_seconds": 3600}}
    )
    call = gateway.open(ANA, "q one two")
    chunks: Any = call.stream(ASK, system="s", max_tokens=8)
    first = next(chunks)
    chunks.close()  # the client went away after the first chunk
    call.close()
    expected = estimate_tokens("s") + estimate_tokens(ASK[0].content) + math.ceil(len(first) / 4)
    assert used(quota, clock) == expected
    seen = metrics.snapshot()["small"]
    assert (seen.samples, seen.error_rate) == (1, 0.0)
    assert gateway.breaker_state("small") is BreakerState.CLOSED


# --- 6. the JWKS: failures, a short negative cache, ttl and rotation --------------------------------


class Flaky:
    def __init__(self, pool: Pool) -> None:
        self.pool, self.down, self.calls = pool, True, 0

    def __call__(self) -> object:
        self.calls += 1
        if self.down:
            raise OSError("network is unreachable")
        return self.pool.jwks()


def cognito(fetch: Flaky, now: list[float], ttl: float = 3600) -> CognitoIdentity:
    return CognitoIdentity(region="us-east-1", user_pool_id="us-east-1_Example", client_id="app-client-1",
             fetch_jwks=fetch, clock=lambda: now[0], jwks_ttl_seconds=ttl)  # type: ignore[arg-type]  # fmt: skip


def test_an_unreachable_jwks_is_a_domain_error_remembered_for_a_short_while() -> None:
    pool, now = Pool(), [NOW]
    fetch = Flaky(pool)
    who = cognito(fetch, now)
    token = pool.token()
    for _ in range(5):
        with pytest.raises(IdentityUnavailableError, match="signing keys"):
            who.authenticate(token)
    assert fetch.calls == 1, "a down JWKS is not hammered by every token"
    now[0] += 31
    with pytest.raises(IdentityUnavailableError):
        who.authenticate(token)
    assert fetch.calls == 2
    fetch.down = False
    now[0] += 31
    assert who.authenticate(token).subject == "user-1"


def test_known_keys_keep_serving_while_the_jwks_is_down_after_their_ttl() -> None:
    pool, now = Pool(), [NOW]
    fetch = Flaky(pool)
    fetch.down = False
    who = cognito(fetch, now, ttl=100)
    token = pool.token(ttl=10_000)
    assert who.authenticate(token)
    fetch.down = True
    now[0] += 101
    assert who.authenticate(token), "stale keys are better than refusing everybody"
    assert fetch.calls == 2


def test_the_ttl_also_applies_to_keys_already_known_so_a_revoked_key_stops_working() -> None:
    pool, now = Pool("old-key"), [NOW]
    fetch = Flaky(pool)
    fetch.down = False
    who = cognito(fetch, now, ttl=100)
    token = pool.token(ttl=10_000)
    assert who.authenticate(token)
    fetch.pool = Pool("new-key")  # the pool rotated: the old key is gone from the JWKS
    now[0] += 50
    assert who.authenticate(token), "inside the ttl the cached key is trusted"
    now[0] += 51
    with pytest.raises(AuthenticationError, match="not recognised"):
        who.authenticate(token)


def test_the_api_answers_503_not_500_when_the_identity_provider_is_down(tmp_path: Path) -> None:
    fetch, now = Flaky(Pool()), [NOW]
    answers, ingest = _plain_parts()
    client = TestClient(create_app(answers=answers, ingest=ingest, identity=cognito(fetch, now)))
    response = client.post(
        "/v1/answers", json={"question": "q"}, headers={"Authorization": f"Bearer {Pool().token()}"}
    )
    assert response.status_code == 503 and "unavailable" in response.json()["detail"]


# --- 8 and 9. cascade of an explicit model, equality edges ----------------------------------------


def test_an_employee_naming_an_allowed_model_never_falls_back_to_one_the_role_may_not_use(tmp_path: Path) -> None:  # fmt: skip
    large = FakeProvider("large")
    providers = {
        "small": FakeProvider("small", mode="down"),
        "large": large,
        "backup": FakeProvider("backup"),
    }
    gateway, _, _ = make_gateway(tmp_path, providers, FakeClock())
    call = gateway.open(ANA, "q one two", model="small")
    assert call.complete(ASK, system="s", max_tokens=8).text == "Answer from backup [1]."
    assert call.route.cascade == ("backup",) and large.calls == []


def test_a_quota_that_is_exactly_spent_refuses_the_next_request(tmp_path: Path) -> None:
    gateway, quota, _, clock = build(
        tmp_path, limits={"tokens": {"amount": 220, "window_seconds": 3600}}
    )
    call = gateway.open(ANA, "q one two")
    call.complete(ASK, system="s", max_tokens=8)
    call.complete(ASK, system="s", max_tokens=8)
    call.close()
    assert used(quota, clock) == 220
    with pytest.raises(QuotaExceededError):
        gateway.open(ANA, "q one two")


def test_a_request_whose_score_equals_the_threshold_is_complex(tmp_path: Path) -> None:
    text = "Compare the lockout rules and explain every gap."
    score = complexity_score(text)
    assert 0 < score < 1
    gateway, _, _ = make_gateway(
        tmp_path, {n: FakeProvider(n) for n in ("small", "large", "backup")}, FakeClock(),
        routing={"strategy": "content", "complexity_threshold": score},
    )  # fmt: skip
    route = gateway.open(Principal("lea", frozenset({"compliance-analyst"})), text).route
    assert route.model == "large" and "complex" in route.reason
