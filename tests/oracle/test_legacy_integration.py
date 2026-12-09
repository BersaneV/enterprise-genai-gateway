"""Oracle (slice 4): the legacy system is slow and flaky, and the platform copes: retries with an idempotency
key (never two tickets), a clear error when it stays down, signed webhooks in, events out (local and EventBridge)."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
from typing import Any

import boto3
import httpx
import pytest
from botocore.stub import Stubber
from doubles_agents import ROOT, serve
from fastapi import FastAPI, Request

sys.path.insert(0, str(ROOT / "tools"))
from legacy_mock.app import Faults, create_app  # noqa: E402

from genai_platform.application.ports import LegacyError, LegacyTimeoutError  # noqa: E402
from genai_platform.domain.agents import TicketDraft, verify_webhook_signature, webhook_signature  # noqa: E402
from genai_platform.infrastructure.aws.events import EventBridgePublisher, EventPublishError  # noqa: E402
from genai_platform.infrastructure.legacy import LegacyTicketClient  # noqa: E402
from genai_platform.infrastructure.local.events import InMemoryEventPublisher  # noqa: E402

DRAFT = TicketDraft("Lockout threshold above AC-7", "Password standard locks at 5 attempts; AC-7 requires 3.", "high")


@pytest.fixture
def legacy() -> Any:
    faults = Faults()
    with serve(create_app(faults, webhook_secret=b"hook-secret")) as url:
        yield faults, url


def _client(url: str, **kw: Any) -> LegacyTicketClient:
    return LegacyTicketClient(url, **{"timeout": 0.5, "attempts": 3, "backoff": 0.01, **kw})


def _tickets(url: str) -> list[dict[str, Any]]:
    return list(httpx.get(f"{url}/tickets", timeout=5).json())


def test_a_ticket_is_created_once_per_idempotency_key(legacy: Any) -> None:
    _, url = legacy
    client = _client(url)
    first, again = client.create(DRAFT, "key-1"), client.create(DRAFT, "key-1")
    assert first.id == again.id and first.status == "open" and first.title == DRAFT.title
    assert len(_tickets(url)) == 1
    assert client.create(DRAFT, "key-2").id != first.id


def test_transient_failures_are_retried_with_the_same_key(legacy: Any) -> None:
    faults, url = legacy
    faults.fail_next = 2
    ticket = _client(url).create(DRAFT, "k")
    assert ticket.id and faults.requests == 3 and len(_tickets(url)) == 1


def test_a_legacy_system_that_stays_down_gives_a_clear_error_and_no_ticket(legacy: Any) -> None:
    faults, url = legacy
    faults.fail_next = 50
    with pytest.raises(LegacyError, match=r"3 attempts.*503") as error:
        _client(url).create(DRAFT, "k")
    assert not isinstance(error.value, LegacyTimeoutError) and faults.requests == 3
    faults.fail_next = 0
    assert _tickets(url) == []


def test_a_client_error_is_not_retried(legacy: Any) -> None:
    faults, url = legacy
    faults.fail_next, faults.fail_status = 1, 400
    with pytest.raises(LegacyError, match="400"):
        _client(url).create(DRAFT, "k")
    assert faults.requests == 1


def test_a_slow_legacy_system_times_out_and_the_retry_never_duplicates_the_ticket(legacy: Any) -> None:
    faults, url = legacy
    faults.delay_next, faults.delay_seconds = 2, 1.0  # both attempts outlive the 0.5 s timeout
    with pytest.raises(LegacyTimeoutError, match=r"2 attempts.*timed out"):
        _client(url, attempts=2).create(DRAFT, "slow")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not _tickets(url):
        time.sleep(0.05)
    time.sleep(1.2)  # let the second slow request finish too
    assert len(_tickets(url)) == 1


def test_a_slow_first_answer_recovers_on_the_retry(legacy: Any) -> None:
    faults, url = legacy
    faults.delay_next, faults.delay_seconds = 1, 1.0
    assert _client(url).create(DRAFT, "k").id
    time.sleep(1.2)
    assert len(_tickets(url)) == 1


def test_a_draft_is_validated_before_it_leaves() -> None:
    with pytest.raises(ValueError, match="severity"):
        TicketDraft("t", "d", "urgent")
    with pytest.raises(ValueError, match="title"):
        TicketDraft("", "d", "low")


# --- webhooks and events ---------------------------------------------------------------------------------


def test_signatures_bind_the_body_and_the_secret() -> None:
    body = b'{"type": "ticket.updated"}'
    sig = webhook_signature(b"s", body)
    assert verify_webhook_signature(b"s", body, sig)
    assert not verify_webhook_signature(b"s", body + b" ", sig)
    assert not verify_webhook_signature(b"other", body, sig)
    assert not verify_webhook_signature(b"s", body, "") and not verify_webhook_signature(b"s", body, "sha256=00")
    assert sig == "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()


def test_the_legacy_system_pushes_signed_events_to_subscribers(legacy: Any) -> None:
    _, url = legacy
    received: list[tuple[bytes, str]] = []
    sink = FastAPI()

    @sink.post("/hook")
    async def hook(request: Request) -> dict[str, bool]:
        received.append((await request.body(), request.headers.get("x-legacy-signature", "")))
        return {"ok": True}

    with serve(sink) as sink_url:
        assert httpx.post(f"{url}/subscriptions", json={"url": f"{sink_url}/hook"}, timeout=5).status_code == 201
        ticket = _client(url).create(DRAFT, "k")
        assert httpx.patch(f"{url}/tickets/{ticket.id}", json={"status": "closed"}, timeout=5).json()["status"] == "closed"
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and len(received) < 2:
            time.sleep(0.05)
    assert [json.loads(b)["type"] for b, _ in received] == ["ticket.created", "ticket.updated"]
    assert all(verify_webhook_signature(b"hook-secret", b, s) for b, s in received)
    assert json.loads(received[1][0])["ticket"]["status"] == "closed"


def test_local_and_eventbridge_publishers_agree_on_the_contract(aws_env: None) -> None:
    local = InMemoryEventPublisher()
    local.publish("ticket.updated", {"ticket_id": "T-1", "status": "closed"})
    assert local.events == [("ticket.updated", {"ticket_id": "T-1", "status": "closed"})]

    client = boto3.client("events", region_name="us-east-1")
    with Stubber(client) as stub:
        detail = json.dumps({"ticket_id": "T-1", "status": "closed"}, sort_keys=True)
        stub.add_response("put_events", {"FailedEntryCount": 0, "Entries": [{"EventId": "e1"}]},
                          {"Entries": [{"Source": "enterprise-genai-gateway", "DetailType": "ticket.updated", "Detail": detail, "EventBusName": "genai"}]})
        EventBridgePublisher(client, "genai").publish("ticket.updated", {"ticket_id": "T-1", "status": "closed"})
        stub.add_response("put_events", {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "InternalFailure", "ErrorMessage": "boom"}]})
        with pytest.raises(EventPublishError, match="InternalFailure"):
            EventBridgePublisher(client, "genai").publish("ticket.updated", {})
        stub.assert_no_pending_responses()
