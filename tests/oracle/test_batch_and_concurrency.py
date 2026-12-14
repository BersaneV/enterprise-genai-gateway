"""Oracle (5b, throughput): the batch endpoint answers in parallel and every item passes the same
authentication, RBAC, rate limit and quota as a single request; concurrent work is bounded and the
excess is refused with a clear error."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from doubles_cache import CacheApi, MeetingProvider, cache_app, wait_until
from doubles_gateway import MODELS, PASSWORDS, PAYROLL, FakeProvider

PAYROLL_DOC = "files/policies/payroll-retention.md"
QUESTIONS = [PASSWORDS, "Are passwords shared between employees?", "Is a password standard rotated?"]
SLOW = {"call_timeout_ms": 8000}


def providers(main: FakeProvider) -> dict[str, FakeProvider]:
    return {**{n: FakeProvider(n) for n in MODELS}, "small": main}


def items(*questions: str) -> list[dict[str, Any]]:
    return [{"question": q} for q in questions]


# --- batch ------------------------------------------------------------------------------------------


def test_a_batch_answers_every_item_in_order_and_in_parallel(tmp_path: Path) -> None:
    meeting = MeetingProvider("small", parties=3)
    api = cache_app(tmp_path, providers=providers(meeting), resilience=SLOW)
    response = api.batch(items(*QUESTIONS))
    assert response.status_code == 200, response.text
    out = response.json()["items"]
    assert [i["index"] for i in out] == [0, 1, 2]
    assert [i["status"] for i in out] == [200, 200, 200], out
    assert [i["result"]["question"] for i in out] == QUESTIONS
    assert meeting.peak == 3
    assert api.used() == 90  # three items, each billed like a request


def test_each_item_passes_rbac_on_its_own(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    out = api.batch(
        [
            {"question": PASSWORDS},
            {"question": PASSWORDS, "model": "large"},
            {"question": PAYROLL, "documents": [PAYROLL_DOC]},
            {"question": PASSWORDS, "model": "nope"},
            {"question": PAYROLL},
        ]
    ).json()["items"]
    assert [i["status"] for i in out] == [200, 403, 403, 422, 200]
    assert "large" in out[1]["error"] and PAYROLL_DOC in out[2]["error"]
    assert PAYROLL_DOC not in [c["doc_id"] for c in out[4]["result"]["citations"]]
    assert [e.kind for e in api.audit.find("ana")].count("access_denied") == 2


def test_each_item_spends_the_rate_limit_and_the_quota(tmp_path: Path) -> None:
    api = cache_app(tmp_path, limits={"requests": {"amount": 2, "window_seconds": 60}})
    out = api.batch(items(*QUESTIONS)).json()["items"]
    assert [i["status"] for i in out] == [200, 200, 429]
    assert out[2]["retry_after"] > 0 and "rate limit" in out[2]["error"]
    quota = cache_app(tmp_path, limits={"tokens": {"amount": 100, "window_seconds": 3600}})
    spent = quota.batch(items(*QUESTIONS)).json()["items"]
    assert [i["status"] for i in spent] == [200, 429, 429]


def test_a_batch_needs_a_token_and_has_a_size_limit(tmp_path: Path) -> None:
    api = cache_app(tmp_path, app_options={"max_batch_items": 2})
    assert api.client.post("/v1/answer-batches", json={"items": items(PASSWORDS)}).status_code == 401  # fmt: skip
    too_big = api.batch(items(*QUESTIONS))
    assert too_big.status_code == 422 and "2" in str(too_big.json()["detail"])
    assert api.batch([]).status_code == 422
    assert api.calls() == 0


def test_a_batch_item_is_served_from_the_cache_like_any_request(tmp_path: Path) -> None:
    api = cache_app(tmp_path)
    api.ask(PASSWORDS)
    calls = api.calls()
    (item,) = api.batch(items(PASSWORDS)).json()["items"]
    assert item["result"]["cache"]["kind"] == "exact" and api.calls() == calls


# --- concurrency control ----------------------------------------------------------------------------


def holding(api: CacheApi, slow: FakeProvider) -> tuple[threading.Thread, list[Any]]:
    """One request in flight, stalled inside the model."""
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(api.ask(PASSWORDS)))
    thread.start()
    wait_until(lambda: len(slow.calls) >= 1)
    return thread, out


def test_work_above_the_limit_is_refused_with_a_clear_error_on_every_route(tmp_path: Path) -> None:
    slow = FakeProvider("small", mode="slow")
    api = cache_app(
        tmp_path, providers=providers(slow), resilience=SLOW,
        app_options={"max_concurrent_answers": 1},
    )  # fmt: skip
    thread, out = holding(api, slow)
    try:
        for route, body in [
            ("/v1/answers", {"question": PASSWORDS}),
            ("/v1/answers/stream", {"question": PASSWORDS}),
            ("/v1/answer-jobs", {"question": PASSWORDS}),
            ("/v1/answer-batches", {"items": items(PASSWORDS)}),
        ]:
            response = api.client.post(route, json=body, headers=api.token("bia"))
            assert response.status_code == 429, route
            assert "concurren" in response.json()["detail"].lower(), route
            assert int(response.headers["retry-after"]) >= 1
        assert api.used("bia") == 0  # refused work costs nothing
        unauthenticated = api.client.post("/v1/answers", json={"question": PASSWORDS})
        assert unauthenticated.status_code == 401  # not a way to probe the load without a token
    finally:
        slow.release()
        thread.join()
    assert out[0].status_code == 200
    assert api.ask(PASSWORDS, who="bia").status_code == 200  # the slot was given back


def test_refused_and_failed_requests_give_their_slot_back(tmp_path: Path) -> None:
    api = cache_app(tmp_path, app_options={"max_concurrent_answers": 1})
    for _ in range(3):
        assert api.ask(PASSWORDS, model="large").status_code == 403
        assert api.ask(PAYROLL, documents=[PAYROLL_DOC]).status_code == 403
        assert api.client.post("/v1/answers/stream", json={"question": PAYROLL, "documents": [PAYROLL_DOC]}, headers=api.token()).status_code == 403  # fmt: skip
        assert api.batch([{"question": PASSWORDS, "model": "nope"}]).status_code == 200
        api.stream(PASSWORDS)
        job = api.client.post("/v1/answer-jobs", json={"question": PASSWORDS}, headers=api.token())
        assert job.status_code == 202, job.text
        url = f"/v1/answer-jobs/{job.json()['id']}"
        wait_until(lambda: api.client.get(url, headers=api.token()).json()["status"] == "succeeded")  # noqa: B023
        wait_until(lambda: api.ask(PASSWORDS).status_code == 200)


def test_a_batch_runs_no_more_at_once_than_the_limit(tmp_path: Path) -> None:
    meeting = MeetingProvider("small", pause=0.05)
    api = cache_app(
        tmp_path, providers=providers(meeting), resilience=SLOW,
        app_options={"max_concurrent_answers": 2},
    )  # fmt: skip
    out = api.batch(items(*QUESTIONS, "Do employees share a password?", "Which days rotate passwords?")).json()  # fmt: skip
    assert [i["status"] for i in out["items"]] == [200] * 5
    assert meeting.peak == 2
