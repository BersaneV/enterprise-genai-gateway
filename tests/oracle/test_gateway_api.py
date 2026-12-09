"""Oracle (5a, API): authentication (local JWT), RBAC by document and by model (403), token quota and
rate limit (429), and the model choice, its reason and the fallbacks shown in every answer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jwt
import pytest
from doubles_gateway import (
    AUDIENCE,
    PASSWORDS,
    PAYROLL,
    SECRET,
    Api,
    FakeProvider,
    gateway_app,
)

from genai_platform.infrastructure.local.identity import LocalJwtIdentity

PAYROLL_DOC = "files/policies/payroll-retention.md"
ANALYST = ("compliance-analyst",)


def events(api: Api, payload: dict[str, Any], **who: Any) -> list[tuple[str, Any]]:
    out, name = [], "message"
    with api.client.stream("POST", "/v1/answers/stream", json=payload, headers=api.token(**who)) as response:  # fmt: skip
        assert response.status_code == 200, response.read()
        for line in response.iter_lines():
            if line.startswith("event:"):
                name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                out.append((name, json.loads(line.removeprefix("data:").strip())))
    return out


# --- authentication --------------------------------------------------------------------------------


def test_every_route_but_the_health_check_needs_a_valid_token(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    assert api.client.get("/healthz").status_code == 200
    for method, url in [("post", "/v1/answers"), ("post", "/v1/answers/stream"), ("post", "/v1/answer-jobs"),
                        ("get", "/v1/approvals"), ("post", "/v1/sql-answers"), ("post", "/v1/reviews")]:  # fmt: skip
        kwargs = {"json": {"question": PASSWORDS}} if method == "post" else {}
        response = getattr(api.client, method)(url, **kwargs)
        assert response.status_code == 401, url
        assert response.headers["www-authenticate"] == "Bearer"
        assert "token" in response.json()["detail"].lower()


def test_bad_tokens_are_401(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    good = api.identity.issue("ana", ["employee"], ttl_seconds=3600)
    forged = jwt.encode({"sub": "ana", "roles": ["compliance-analyst"], "aud": AUDIENCE, "iss": "genai-gateway-local",
                         "exp": api.clock.now() + 3600}, b"another-secret-of-at-least-32-bytes!!", algorithm="HS256")  # fmt: skip
    unsigned = jwt.encode({"sub": "ana", "roles": ["compliance-analyst"], "aud": AUDIENCE, "iss": "genai-gateway-local",
                           "exp": api.clock.now() + 3600}, None, algorithm="none")  # fmt: skip
    wrong_audience = LocalJwtIdentity(SECRET, audience="someone-else", issuer="genai-gateway-local", clock=api.clock.now)  # fmt: skip
    tampered = good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB")
    for token in [forged, unsigned, wrong_audience.issue("ana", ["employee"], ttl_seconds=60), tampered, "garbage", ""]:  # fmt: skip
        response = api.client.post("/v1/answers", json={"question": PASSWORDS}, headers={"Authorization": f"Bearer {token}"})  # fmt: skip
        assert response.status_code == 401, token[:30]
    assert api.ask(PASSWORDS).status_code == 200


def test_an_expired_token_is_401_and_the_expiry_is_the_one_in_the_token(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    headers = api.token(ttl=60)
    api.clock.advance(59)
    assert api.client.post("/v1/answers", json={"question": PASSWORDS}, headers=headers).status_code == 200  # fmt: skip
    api.clock.advance(1)
    response = api.client.post("/v1/answers", json={"question": PASSWORDS}, headers=headers)
    assert response.status_code == 401 and "expired" in response.json()["detail"].lower()


def test_a_token_without_roles_is_authenticated_but_reads_nothing(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    body = api.ask(PASSWORDS, roles=()).json()
    assert body["grounded"] is False and body["citations"] == []


# --- RBAC: documents -------------------------------------------------------------------------------


def test_a_passage_the_role_may_not_read_never_reaches_the_model_or_the_answer(tmp_path: Path) -> None:  # fmt: skip
    small = FakeProvider("small")
    api = gateway_app(tmp_path, {"small": small, "large": FakeProvider("large"), "backup": FakeProvider("backup")})
    body = api.ask(PAYROLL).json()
    assert body["grounded"] is False and body["citations"] == []
    assert all("seven years" not in str(call) for call in small.calls)
    analyst = api.ask(PAYROLL, who="lea", roles=ANALYST).json()
    assert analyst["grounded"] is True and analyst["citations"][0]["doc_id"] == PAYROLL_DOC


def test_asking_for_a_document_the_role_may_not_read_is_403_and_audited(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    response = api.ask(PAYROLL, documents=[PAYROLL_DOC])
    assert response.status_code == 403
    detail = response.json()["detail"]
    assert PAYROLL_DOC in detail and "employee" in detail
    denied = [e for e in api.audit.find("ana") if e.kind == "access_denied"]
    assert len(denied) == 1 and denied[0].detail["resource"] == PAYROLL_DOC and denied[0].detail["kind"] == "document"  # fmt: skip
    allowed = api.ask(PAYROLL, who="lea", roles=ANALYST, documents=[PAYROLL_DOC])
    assert allowed.status_code == 200 and allowed.json()["citations"][0]["doc_id"] == PAYROLL_DOC


# --- RBAC: models ----------------------------------------------------------------------------------


def test_a_model_the_role_may_not_use_is_403_and_audited(tmp_path: Path) -> None:
    large = FakeProvider("large")
    api = gateway_app(tmp_path, {"small": FakeProvider("small"), "large": large, "backup": FakeProvider("backup")})
    response = api.ask(PASSWORDS, model="large")
    assert response.status_code == 403
    assert "large" in response.json()["detail"] and "employee" in response.json()["detail"]
    assert large.calls == []
    denied = [e for e in api.audit.find("ana") if e.kind == "access_denied"]
    assert len(denied) == 1 and denied[0].detail["kind"] == "model" and denied[0].detail["resource"] == "large"  # fmt: skip
    ok = api.ask(PASSWORDS, who="lea", roles=ANALYST, model="large")
    assert ok.status_code == 200 and ok.json()["model"] == "large"
    assert ok.json()["route"]["strategy"] == "explicit"


def test_a_model_that_is_not_in_the_catalog_is_422(tmp_path: Path) -> None:
    response = gateway_app(tmp_path).ask(PASSWORDS, model="gpt-9000")
    assert response.status_code == 422 and "gpt-9000" in response.json()["detail"]


# --- quota and rate limit --------------------------------------------------------------------------


def test_a_token_quota_that_is_spent_is_429_until_the_window_ends(tmp_path: Path) -> None:
    providers = {n: FakeProvider(n, tokens=(60, 50)) for n in ("small", "large", "backup")}
    api = gateway_app(tmp_path, providers, limits={"tokens": {"amount": 100, "window_seconds": 3600}})
    assert api.ask(PASSWORDS).status_code == 200, "the quota is checked before a call, billed after"
    blocked = api.ask(PASSWORDS)
    assert blocked.status_code == 429
    assert "quota" in blocked.json()["detail"].lower() and "tokens" in blocked.json()["detail"].lower()
    assert 1 <= int(blocked.headers["retry-after"]) <= 3600
    assert api.ask(PASSWORDS, who="bia").status_code == 200, "the quota is per user"
    api.clock.advance(3600)
    assert api.ask(PASSWORDS).status_code == 200


def test_the_rate_limit_is_429_with_retry_after_and_is_per_user(tmp_path: Path) -> None:
    api = gateway_app(tmp_path, limits={"requests": {"amount": 2, "window_seconds": 60}})
    assert [api.ask(PASSWORDS).status_code for _ in range(2)] == [200, 200]
    blocked = api.ask(PASSWORDS)
    assert blocked.status_code == 429 and "rate limit" in blocked.json()["detail"].lower()
    assert blocked.headers["retry-after"] == "60"
    assert api.ask(PASSWORDS, who="bia").status_code == 200
    api.clock.advance(60)
    assert api.ask(PASSWORDS).status_code == 200


# --- the choice is in the response -----------------------------------------------------------------


def test_the_answer_says_which_model_answered_why_and_what_else_was_tried(tmp_path: Path) -> None:
    providers = {"small": FakeProvider("small", mode="down"), "large": FakeProvider("large"), "backup": FakeProvider("backup")}  # fmt: skip
    api = gateway_app(tmp_path, providers)
    body = api.ask(PASSWORDS).json()
    assert body["model"] == "backup"
    route = body["route"]
    assert route["selected"] == "small" and route["strategy"] == "static" and route["reason"]
    assert route["fallbacks"] == ["backup"] and route["cascade"] == ["backup"]
    assert route["complexity"] is None


def test_the_stream_ends_with_the_same_route(tmp_path: Path) -> None:
    api = gateway_app(tmp_path)
    done = dict(events(api, {"question": PASSWORDS}))["done"]
    assert done["model"] == "small" and done["route"]["selected"] == "small"


def test_the_async_job_also_goes_through_the_gateway(tmp_path: Path) -> None:
    api = gateway_app(tmp_path, limits={"requests": {"amount": 1, "window_seconds": 60}})
    assert api.ask(PASSWORDS).status_code == 200
    created = api.client.post("/v1/answer-jobs", json={"question": PASSWORDS}, headers=api.token())
    assert created.status_code == 429, "jobs spend the same rate limit; refusing happens at submission"


def test_routing_by_content_sends_a_simple_question_to_the_small_model_and_a_complex_one_to_the_large(tmp_path: Path) -> None:  # fmt: skip
    api = gateway_app(tmp_path, routing={"strategy": "content"})
    simple = api.ask(PASSWORDS, who="lea", roles=ANALYST).json()
    complex_ = api.ask(
        "Compare the password rotation rules with the payroll retention rules, explain the differences "
        "and recommend how People Operations should reconcile them step by step.",
        who="lea", roles=ANALYST,
    ).json()  # fmt: skip
    assert (simple["model"], simple["route"]["strategy"]) == ("small", "content")
    assert simple["route"]["complexity"] < 0.5 and "simple" in simple["route"]["reason"]
    assert (complex_["model"], complex_["route"]["strategy"]) == ("large", "content")
    assert complex_["route"]["complexity"] >= 0.5 and "complex" in complex_["route"]["reason"]


def test_routing_by_content_never_sends_a_complex_question_to_a_model_the_role_may_not_use(tmp_path: Path) -> None:  # fmt: skip
    api = gateway_app(tmp_path, routing={"strategy": "content"})
    body = api.ask(
        "Compare the password rotation rules with the payroll retention rules, explain the differences "
        "and recommend how People Operations should reconcile them step by step."
    ).json()  # fmt: skip
    assert body["model"] == "small" and "permit" in body["route"]["reason"]


def test_routing_by_metric_picks_the_model_that_measures_best(tmp_path: Path) -> None:
    api = gateway_app(tmp_path, routing={"strategy": "metric", "metric": "latency"})
    for _ in range(3):
        api.metrics.record("large", latency_ms=200, ok=True)
        api.metrics.record("small", latency_ms=2000, ok=True)
    body = api.ask(PASSWORDS, who="lea", roles=ANALYST).json()
    assert (body["model"], body["route"]["strategy"]) == ("large", "metric")
    assert "latency" in body["route"]["reason"]
    for _ in range(10):
        api.metrics.record("large", latency_ms=200, ok=False)
    after = api.ask(PASSWORDS, who="lea", roles=ANALYST).json()
    assert after["model"] == "small", "a model that mostly fails is not the fastest one"


def test_routing_by_metric_without_measurements_falls_back_to_the_default_and_says_so(tmp_path: Path) -> None:  # fmt: skip
    body = gateway_app(tmp_path, routing={"strategy": "metric"}).ask(PASSWORDS).json()
    assert body["model"] == "small" and "no measurements" in body["route"]["reason"]


# --- the catalog file ------------------------------------------------------------------------------


def test_editing_the_catalog_file_changes_the_model_without_a_restart(tmp_path: Path) -> None:
    from doubles_gateway import catalog_file

    api = gateway_app(tmp_path)
    assert api.ask(PASSWORDS).json()["model"] == "small"
    catalog_file(api.catalog_path, routing={"default": "backup"})
    assert api.ask(PASSWORDS).json()["model"] == "backup"
    catalog_file(api.catalog_path, routing={"default": "small"}, limits={"requests": {"amount": 1, "window_seconds": 60}})  # fmt: skip
    assert api.ask(PASSWORDS).status_code == 200 and api.ask(PASSWORDS).status_code == 429, "limits reload too"  # fmt: skip


def test_a_broken_catalog_file_keeps_the_last_good_one(tmp_path: Path) -> None:
    api = gateway_app(tmp_path, routing={"default": "backup"})
    assert api.ask(PASSWORDS).json()["model"] == "backup"
    api.catalog_path.write_text("models: [this is not a catalog\n", encoding="utf-8")
    assert api.ask(PASSWORDS).json()["model"] == "backup"
    api.catalog_path.write_text("version: 1\nmodels: {}\nrouting: {default: ghost}\n", encoding="utf-8")
    assert api.ask(PASSWORDS).json()["model"] == "backup", "a catalog whose default does not exist is invalid"  # fmt: skip


@pytest.mark.parametrize("text", [
    "What is the password rotation period?",
    "Who approves exceptions?",
    "When is payroll destroyed?",
    "How long are logs kept?",
    "Is the VPN mandatory?",
    "Where is the incident runbook?",
])  # fmt: skip
def test_the_complexity_score_keeps_short_lookups_below_the_threshold(text: str) -> None:
    from genai_platform.domain.routing import complexity_score

    assert complexity_score(text) < 0.5


@pytest.mark.parametrize("text", [
    "Compare the lockout rules of the password standard with NIST AC-7 and explain every gap.",
    "Analyze the trade-offs between retaining payroll records for seven years and minimizing personal "
    "data, then recommend a policy.",
    "Explain step by step how an incident is escalated, why each step exists, and what would change if "
    "the breach involved a processor.",
    "Summarize the differences between the retention schedule and the records policy, evaluate the "
    "risks of each and propose a remediation plan.",
])  # fmt: skip
def test_the_complexity_score_puts_multi_part_reasoning_requests_above_it(text: str) -> None:
    from genai_platform.domain.routing import complexity_score

    assert complexity_score(text) >= 0.5
