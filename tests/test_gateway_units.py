"""Slice 5a units: catalog validation and reload, the routers' corners, metrics, the gateway's
audit trail and limits, the local JWT's claims and the composition's secret rules."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from doubles_gateway import (
    AUDIENCE,
    MODELS,
    PASSWORDS,
    SECRET,
    FakeClock,
    FakeProvider,
    catalog_file,
    gateway_app,
    make_gateway,
)

from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ports import (
    AccessDeniedError,
    AuthenticationError,
    QuotaExceededError,
    RateLimitedError,
    RouteRequest,
)
from genai_platform.application.routing import MetricRouter, StaticRouter
from genai_platform.domain.answers import Message
from genai_platform.domain.identity import Principal
from genai_platform.domain.models import CatalogError, parse_catalog
from genai_platform.domain.resilience import backoff_delay
from genai_platform.domain.routing import ModelMetrics, complexity_score
from genai_platform.infrastructure.local.access import load_access
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import InMemoryAuditLog
from genai_platform.infrastructure.local.metrics import InMemoryMetrics

ANA = Principal("ana", frozenset({"employee"}))
LEA = Principal("lea", frozenset({"compliance-analyst"}))
ASK = [Message("user", "What is the lockout rule?")]


def good() -> dict[str, Any]:
    return {
        "version": "1",
        "models": copy.deepcopy(MODELS),
        "routing": {"default": "small", "cascade": ["small", "backup"]},
    }


def broken(path: str, value: Any) -> dict[str, Any]:
    data = good()
    node = data
    *keys, last = path.split(".")
    for key in keys:
        node = node[key]
    node[last] = value
    return data


# --- the catalog -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "models"),
        ({"models": {}}, "must not be empty"),
        (broken("routing.cascade", ""), "cascade"),
        (broken("routing.cascade", {}), "cascade"),
        (broken("routing.cascade", [None]), "cascade"),
        (broken("models.small.roles", None), "roles"),
        (broken("models.small.roles", 1), "roles"),
        (broken("resilience", []), "resilience"),
        (broken("routing.min_samples", float("inf")), "min_samples"),
        (broken("version", []), "version"),
        (broken("models.small.tier", None), "tier"),
        (broken("limits", {"tokens": {"amount": True, "window_seconds": 1}}), "amount"),
        (broken("limits", []), "limits"),
        (broken("models.small.roles", []), "roles"),
        (broken("models.small.roles", "*"), "roles"),
        (broken("routing.default", "ghost"), "not in models"),
        (broken("routing.cascade", ["small", "ghost"]), "not in models"),
        (broken("routing.strategy", "random"), "strategy"),
        (broken("routing.metric", "vibes"), "metric"),
        (broken("models.small.cost", {"input_per_1k": -1}), "non-negative"),
        (broken("limits", {"tokens": {"amount": 0, "window_seconds": 60}}), "amount"),
        (broken("limits", {"requests": {"amount": 5}}), "window_seconds"),
        (broken("resilience", {"attempts_per_model": 0}), "attempts_per_model"),
        (broken("resilience", {"backoff_jitter": 2}), "backoff_jitter"),
    ],
)
def test_an_invalid_catalog_says_what_is_wrong(data: Any, message: str) -> None:
    with pytest.raises(CatalogError, match=message):
        parse_catalog(data)


def test_a_valid_catalog_exposes_models_by_role_in_catalog_order() -> None:
    catalog = parse_catalog(good())
    assert catalog.allowed(["employee"]) == ("small", "backup")
    assert catalog.allowed(["compliance-analyst"]) == ("small", "large", "backup")
    assert catalog.allowed([]) == ("small", "backup"), "'*' means every authenticated caller"
    assert catalog.models["large"].cost(1000, 1000) == pytest.approx(0.018)


def test_the_file_catalog_must_load_the_first_time_and_reports_why_a_reload_failed(
    tmp_path: Path,
) -> None:
    path = tmp_path / "models.yaml"
    path.write_text("models: [", encoding="utf-8")
    with pytest.raises(CatalogError, match="not valid YAML"):
        FileModelCatalog(path)
    catalog_file(path)
    catalogs = FileModelCatalog(path)
    first = catalogs.current()
    path.write_text("version: 2026-13-01")
    assert catalogs.current() is first and "not valid YAML" in catalogs.last_error
    path.write_text("version: 1\nmodels: {}\nrouting: {default: x}\n", encoding="utf-8")
    assert catalogs.current() is first and "must not be empty" in catalogs.last_error
    catalog_file(path, routing={"default": "backup"})
    assert catalogs.current().routing.default == "backup" and catalogs.last_error == ""
    path.unlink()
    assert catalogs.current().routing.default == "backup" and "No such file" in catalogs.last_error


def test_the_shipped_catalog_and_identity_files_are_valid() -> None:
    root = Path(__file__).resolve().parents[1]
    catalog = parse_catalog(yaml.safe_load((root / "policies" / "models.yaml").read_text()))
    assert catalog.routing.strategy == "content"
    assert catalog.allowed(["employee"]) == ("granite4:3b", "qwen3.5:4b")
    assert catalog.allowed(["compliance-analyst"])[-1] == "gpt-oss:20b"
    users = yaml.safe_load((root / "policies" / "identity.yaml").read_text())["users"]
    assert users["visitor"] == [] and users["ana"] == ["employee"]


# --- routers ---------------------------------------------------------------------------------------


def request(text: str, *allowed: str) -> RouteRequest:
    return RouteRequest(text, tuple(allowed))


def test_the_static_router_says_when_the_default_is_not_for_this_caller() -> None:
    data = good()
    data["routing"]["default"] = "large"
    route = StaticRouter().route(parse_catalog(data), request("q", "small", "backup"), {})
    assert route.model == "small" and "not permitted" in route.reason
    assert route.cascade == ("backup",)


@pytest.mark.parametrize(
    ("metric", "expected"),
    [("latency", "backup"), ("error_rate", "small"), ("cost", "small")],
)
def test_the_metric_router_follows_the_objective_of_the_catalog(metric: str, expected: str) -> None:
    data = good()
    data["routing"]["metric"] = metric
    catalog = parse_catalog(data)
    seen = {
        "small": ModelMetrics(samples=10, error_rate=0.0, latency_ms=900),
        "backup": ModelMetrics(samples=10, error_rate=0.2, latency_ms=100),
        "large": ModelMetrics(samples=2, error_rate=0.0, latency_ms=1),  # too few samples to count
    }
    route = MetricRouter().route(catalog, request("q", "small", "large", "backup"), seen)
    word = {"latency": "latency", "error_rate": "error rate", "cost": "price"}[metric]
    assert route.model == expected
    assert word in route.reason


def test_the_complexity_score_is_a_bounded_deterministic_number() -> None:
    texts = ["", "hi", "why " * 200, "Compare and explain the trade-offs? Why? Recommend a plan."]
    for text in texts:
        assert 0.0 <= complexity_score(text) <= 1.0 and complexity_score(text) == complexity_score(
            text
        )
    assert complexity_score("word " * 500) < 0.5, "length alone never makes a request complex"


def test_the_metrics_window_keeps_the_recent_calls_only() -> None:
    metrics = InMemoryMetrics(window=3)
    for ms, ok in [(100, False), (200, True), (300, True), (400, True)]:
        metrics.record("m", latency_ms=ms, ok=ok, input_tokens=1, output_tokens=2)
    seen = metrics.snapshot()["m"]
    assert (seen.samples, seen.error_rate, seen.latency_ms) == (3, 0.0, 300.0)
    assert (seen.input_tokens, seen.output_tokens) == (3, 6)


# --- the gateway: audit, limits, no permitted model ------------------------------------------------


def gateway_for(
    tmp_path: Path, **sections: Any
) -> tuple[ModelGateway, FakeClock, InMemoryAuditLog]:
    clock, audit = FakeClock(), InMemoryAuditLog()
    providers = {n: FakeProvider(n, tokens=(60, 50)) for n in MODELS}
    gateway, _, _ = make_gateway(tmp_path, providers, clock, audit, **sections)
    return gateway, clock, audit


def test_a_caller_with_no_permitted_model_is_denied_and_audited(tmp_path: Path) -> None:
    models = {n: {**spec, "roles": ["compliance-analyst"]} for n, spec in MODELS.items()}
    clock, audit = FakeClock(), InMemoryAuditLog()
    gateway, _, _ = make_gateway(tmp_path, {n: FakeProvider(n) for n in models}, clock, audit)
    catalog_file(tmp_path / "models.yaml", models=models)
    with pytest.raises(AccessDeniedError, match="no model is available"):
        gateway.open(ANA, "q one two")
    assert [e.kind for e in audit.find("ana")] == ["access_denied"]


def test_limits_that_are_hit_are_audited(tmp_path: Path) -> None:
    gateway, clock, audit = gateway_for(
        tmp_path,
        limits={
            "tokens": {"amount": 100, "window_seconds": 60},
            "requests": {"amount": 2, "window_seconds": 60},
        },
    )
    gateway.open(ANA, "q one two").complete(ASK, system="s", max_tokens=8)  # bills 110 tokens
    with pytest.raises(QuotaExceededError) as quota:
        gateway.open(ANA, "q one two")
    assert quota.value.retry_after == 60 and quota.value.kind == "tokens"
    with pytest.raises(RateLimitedError) as rate:
        gateway.open(ANA, "q one two")
    assert rate.value.retry_after == 60 and rate.value.kind == "requests"
    assert [e.kind for e in audit.find("ana")] == ["limit_exceeded", "limit_exceeded"]
    clock.advance(60)
    gateway.open(ANA, "q one two")


def test_a_stream_is_billed_by_its_estimated_tokens(tmp_path: Path) -> None:
    gateway, _, _ = gateway_for(tmp_path, limits={"tokens": {"amount": 10, "window_seconds": 60}})
    call = gateway.open(ANA, "q one two")
    assert "".join(call.stream(ASK, system="system prompt", max_tokens=8)).startswith("Answer")
    with pytest.raises(QuotaExceededError):
        gateway.open(ANA, "q one two")


def test_a_failed_first_try_is_in_the_metrics_as_an_error(tmp_path: Path) -> None:
    clock = FakeClock()
    flaky = FakeProvider("small", fail_first=1)
    gateway, metrics, _ = make_gateway(
        tmp_path,
        {"small": flaky, "large": FakeProvider("large"), "backup": FakeProvider("backup")},
        clock,
        resilience={"attempts_per_model": 2},
    )
    gateway.open(ANA, "q one two").complete(ASK, system="s", max_tokens=8)
    assert metrics.snapshot()["small"].samples == 2
    assert metrics.snapshot()["small"].error_rate == 0.5


def test_a_reloaded_catalog_with_new_breaker_thresholds_starts_a_fresh_breaker(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    down = FakeProvider("small", mode="down")
    providers = {"small": down, "large": FakeProvider("large"), "backup": FakeProvider("backup")}
    gateway, _, path = make_gateway(tmp_path, providers, clock, resilience={"breaker_failures": 1})
    gateway.open(ANA, "q one two").complete(ASK, system="s", max_tokens=8)
    assert gateway.breaker_state("small").value == "open"
    catalog_file(path, resilience={"breaker_failures": 5})
    assert gateway.breaker_state("small").value == "closed"


# --- the answer's audit trail carries the route ----------------------------------------------------


def test_the_audit_record_of_an_answer_carries_the_gateway_decision(tmp_path: Path) -> None:
    providers = {
        "small": FakeProvider("small", mode="down"),
        "large": FakeProvider("large"),
        "backup": FakeProvider("backup"),
    }
    api = gateway_app(tmp_path, providers)
    answer_id = api.ask(PASSWORDS).json()["answer_id"]
    (event,) = [e for e in api.audit.find(answer_id) if e.kind == "answer"]
    assert event.detail["model"] == "backup"
    route = json.loads(json.dumps(event.detail["route"]))
    assert (route["selected"], route["model"], route["fallbacks"]) == (
        "small",
        "backup",
        ["backup"],
    )
    json.dumps(event.detail)  # the audit log stores it as JSON


# --- local JWT -------------------------------------------------------------------------------------


def jwt_with(clock: FakeClock, **claims: Any) -> str:
    body = {
        "sub": "ana",
        "roles": ["employee"],
        "aud": AUDIENCE,
        "iss": "genai-gateway-local",
        "exp": clock.now() + 60,
    }
    body.update(claims)
    return jwt.encode({k: v for k, v in body.items() if v is not None}, SECRET, algorithm="HS256")


@pytest.mark.parametrize(
    ("claims", "message"),
    [
        ({"sub": None}, "sub"),
        ({"exp": None}, "exp"),
        ({"aud": None}, "aud"),
        ({"iss": "someone"}, "issuer"),
        ({"roles": "employee"}, "roles"),
        ({"roles": [1, 2]}, "roles"),
    ],
)
def test_a_local_token_must_carry_every_claim_and_well_typed_roles(
    claims: dict[str, Any], message: str
) -> None:
    clock = FakeClock()
    who = LocalJwtIdentity(SECRET, audience=AUDIENCE, clock=clock.now)
    with pytest.raises(AuthenticationError, match=message):
        who.authenticate(jwt_with(clock, **claims))


def test_a_local_token_without_roles_has_none() -> None:
    clock = FakeClock()
    who = LocalJwtIdentity(SECRET, audience=AUDIENCE, clock=clock.now)
    assert who.authenticate(jwt_with(clock, roles=None)).roles == frozenset()


def test_a_document_uploaded_through_the_api_is_readable_by_the_roles_of_the_policy() -> None:
    """The upload route files a document under the `uploads` domain; if no role listed it, nobody
    could ever read what they just uploaded."""
    policy = load_access(Path(__file__).resolve().parents[1] / "policies" / "access.yaml")
    assert policy.allows("employee", "uploads")
    assert policy.allows("compliance-analyst", "uploads")
    assert not policy.allows("visitor", "uploads"), "a role the policy does not list reads nothing"


@pytest.mark.parametrize("cascade", [None, 1, "small"])
def test_bad_cascade_keeps_the_file_catalog(tmp_path: Path, cascade: object) -> None:
    path = catalog_file(tmp_path / "models.yaml")
    catalogs = FileModelCatalog(path)
    first = catalogs.current()
    path.write_text("version: 2026-13-01")
    assert catalogs.current() is first and "not valid YAML" in catalogs.last_error
    data = broken("routing.cascade", cascade)
    path.write_text(yaml.safe_dump(data))
    assert catalogs.current() is first
    with pytest.raises(CatalogError, match="cascade"):
        parse_catalog(data)


def test_equal_cost_prefers_lower_latency() -> None:
    data = good()
    data["routing"].update(strategy="metric", metric="cost")
    data["models"]["backup"]["cost"] = data["models"]["small"]["cost"]
    seen = {
        "small": ModelMetrics(samples=10, error_rate=0.0, latency_ms=900),
        "backup": ModelMetrics(samples=10, error_rate=0.2, latency_ms=100),
    }
    route = MetricRouter().route(parse_catalog(data), request("q", "small", "backup"), seen)
    assert route.model == "backup"


def test_jitter_changes_per_attempt_at_the_cap() -> None:
    assert backoff_delay(1, base=1, cap=1, seed="small") != backoff_delay(
        2, base=1, cap=1, seed="small"
    )
