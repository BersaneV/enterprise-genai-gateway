"""Mock of a legacy REST ticket system (slice 4), used by the tests and the demo.

It misbehaves the way real legacy systems do, on request: `Faults.fail_next` answers the next N
requests with `fail_status`, `delay_next` delays the next N by `delay_seconds`. Creating a ticket
honours the `Idempotency-Key` header; every change is pushed, HMAC-signed, to subscribers.

Run:  uv run python tools/legacy_mock/app.py --port 8200 [--delay 2 --fail 2]
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import threading
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

SIGNATURE_HEADER = "X-Legacy-Signature"


@dataclass
class Faults:
    fail_next: int = 0
    fail_status: int = 503
    delay_next: int = 0
    delay_seconds: float = 0.0
    requests: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def take(self) -> tuple[int | None, float]:
        """Count the request and say which fault (if any) applies to it."""
        with self._lock:
            self.requests += 1
            delay = 0.0
            if self.delay_next > 0:
                self.delay_next -= 1
                delay = self.delay_seconds
            if self.fail_next > 0:
                self.fail_next -= 1
                return self.fail_status, delay
            return None, delay


class TicketIn(BaseModel):
    title: str
    description: str = ""
    severity: str = "medium"


class StatusIn(BaseModel):
    status: str


class SubscriptionIn(BaseModel):
    url: str


def _sign(secret: bytes, body: bytes) -> str:
    return "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()


def create_app(
    faults: Faults | None = None, webhook_secret: bytes = b"legacy-webhook-secret"
) -> FastAPI:
    faults = faults or Faults()
    app = FastAPI(title="Legacy ticket system (mock)")
    tickets: dict[str, dict[str, Any]] = {}
    keys: dict[str, str] = {}
    subscribers: list[str] = []
    lock = threading.Lock()
    app.state.faults, app.state.tickets, app.state.subscribers = faults, tickets, subscribers

    async def misbehave() -> JSONResponse | None:
        status, delay = faults.take()
        if delay:
            await asyncio.sleep(delay)
        if status:
            return JSONResponse({"detail": "legacy system says no"}, status_code=status)
        return None

    async def publish(event_type: str, ticket: dict[str, Any]) -> None:
        body = json.dumps({"type": event_type, "ticket": ticket}).encode()
        headers = {
            SIGNATURE_HEADER: _sign(webhook_secret, body),
            "Content-Type": "application/json",
        }
        async with httpx.AsyncClient(timeout=5) as client:
            for url in list(subscribers):
                # a subscriber that is down misses the event; the mock does not retry
                with contextlib.suppress(httpx.HTTPError):
                    await client.post(url, content=body, headers=headers)

    @app.post("/tickets", status_code=201)
    async def create(ticket: TicketIn, request: Request) -> Any:
        if (failure := await misbehave()) is not None:
            return failure
        key = request.headers.get("idempotency-key", "")
        with lock:
            if key and key in keys:
                return tickets[keys[key]]
            created = {"id": f"LEG-{len(tickets) + 1:04d}", **ticket.model_dump(), "status": "open"}
            tickets[created["id"]] = created
            if key:
                keys[key] = created["id"]
        await publish("ticket.created", created)
        return created

    @app.get("/tickets")
    def listing() -> list[dict[str, Any]]:
        return list(tickets.values())

    @app.get("/tickets/{ticket_id}")
    def read(ticket_id: str) -> dict[str, Any]:
        if ticket_id not in tickets:
            raise HTTPException(404, "no such ticket")
        return tickets[ticket_id]

    @app.patch("/tickets/{ticket_id}")
    async def update(ticket_id: str, change: StatusIn) -> dict[str, Any]:
        if ticket_id not in tickets:
            raise HTTPException(404, "no such ticket")
        tickets[ticket_id]["status"] = change.status
        await publish("ticket.updated", tickets[ticket_id])
        return tickets[ticket_id]

    @app.post("/subscriptions", status_code=201)
    def subscribe(subscription: SubscriptionIn) -> dict[str, str]:
        subscribers.append(subscription.url)
        return {"id": uuid.uuid4().hex}

    return app


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8200)
    parser.add_argument(
        "--delay", type=float, default=0.0, help="seconds of delay on every request"
    )
    parser.add_argument("--fail", type=int, default=0, help="answer the first N requests with 503")
    args = parser.parse_args()
    mock = Faults(
        fail_next=args.fail, delay_next=10**9 if args.delay else 0, delay_seconds=args.delay
    )
    uvicorn.run(create_app(mock), host="127.0.0.1", port=args.port)
