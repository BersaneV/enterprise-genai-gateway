"""The compliance-review demo with the real model: both human decisions, N attempts, honest numbers.

For every attempt the review must pause for approval with no ticket in the legacy system; then a
human says yes (the ticket must appear, once) or no (the run must end with no ticket). Failures are
recorded, not hidden: local models are less reliable at tool calling than hosted ones.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from genai_platform.application.reviews import ReviewRecord, ReviewService
from genai_platform.domain.agents import RunStatus

REPORTS = Path(__file__).resolve().parents[4] / "evals" / "reports" / "slice-04"
QUESTION = (
    "Our security baseline requires locking an account after at most 3 consecutive failed logon "
    "attempts (NIST AC-7, with the organization-defined number set to 3). Check the password "
    "standard against it. If it does not meet the baseline, propose a ticket to fix it."
)
Stack = Callable[
    [], AbstractContextManager[tuple[ReviewService, Callable[[], list[dict[str, Any]]], str]]
]


@dataclass
class Attempt:
    path: str  # approve | deny
    ok: bool
    reason: str
    seconds: float
    status: str
    tools: list[str]
    tickets_before: int
    tickets_after: int


def _one(
    service: ReviewService, tickets: Callable[[], list[dict[str, Any]]], path: str
) -> tuple[Attempt, ReviewRecord]:
    started, before = time.monotonic(), len(tickets())
    review = service.run(service.create(QUESTION, requester="demo").id)
    approvals = [a for a in review.approvals if a.status == "pending"]
    reason = ""
    if review.status is not RunStatus.AWAITING_APPROVAL or not approvals:
        why = review.error or review.answer[:120]
        reason = f"never asked for approval (status {review.status.value}: {why})"
    elif len(tickets()) != before:
        reason = "a ticket existed before the decision"
    else:
        review = service.decide(
            approvals[0].id, approved=path == "approve", decided_by="demo-approver"
        )
        created = len(tickets()) - before
        if path == "approve":
            if review.status is not RunStatus.COMPLETED:
                reason = (
                    f"did not complete after the yes (status {review.status.value}: {review.error})"
                )
            elif created != 1:
                reason = f"{created} tickets created after the yes, expected 1"
        elif review.status is not RunStatus.DENIED:
            reason = f"did not end as denied after the no (status {review.status.value})"
        elif created:
            reason = f"{created} tickets created after the no"
    attempt = Attempt(
        path, not reason, reason or "ok", round(time.monotonic() - started, 1), review.status.value,
        [f"{t.agent}:{t.tool}" for t in review.trail], before, len(tickets()),
    )  # fmt: skip
    return attempt, review


def _transcript(review: ReviewRecord, path: str, tickets: list[dict[str, Any]]) -> str:
    lines = [f"## {path.capitalize()} path\n", f"Request: {review.question}\n", "Tool trail:\n"]
    for i, call in enumerate(review.trail, 1):
        args = json.dumps(dict(call.arguments), ensure_ascii=False)
        lines.append(f"{i}. `{call.agent}` called `{call.tool}` {args} -> {call.status}")
        lines.append(f"   > {call.output[:300].replace(chr(10), ' ')}")
    for a in review.approvals:
        args = json.dumps(a.arguments, ensure_ascii=False)
        lines.append(
            f"\nApproval `{a.id}`: {a.agent} asked to run `{a.tool}` with {args}"
            f" -> **{a.status}** by {a.decided_by}"
        )
    reason = review.stop_reason.value if review.stop_reason else "-"
    lines.append(f"\nFinal status: {review.status.value} ({reason})")
    if review.answer:
        lines.append(f"\nAgent answer:\n\n> {review.answer}")
    lines.append(
        f"\nTickets in the legacy system afterwards: {json.dumps(tickets, ensure_ascii=False)}\n"
    )
    return "\n".join(lines)


def demo(stack: Stack, attempts: int, reports: Path = REPORTS, today: date | None = None) -> int:
    reports.mkdir(parents=True, exist_ok=True)
    results: list[Attempt] = []
    transcripts: dict[str, str] = {}
    with stack() as (service, tickets, model):
        for n in range(1, attempts + 1):
            for path in ("approve", "deny"):
                attempt, review = _one(service, tickets, path)
                results.append(attempt)
                verdict = "PASS" if attempt.ok else "FAIL"
                print(
                    f"attempt {n} {path}: {verdict} {attempt.reason} ({attempt.seconds}s)",
                    flush=True,
                )
                if attempt.ok and path not in transcripts:
                    transcripts[path] = _transcript(review, path, tickets())
    summary = {
        path: f"{sum(a.ok for a in results if a.path == path)}/{attempts}"
        for path in ("approve", "deny")
    }
    stamp = (today or date.today()).isoformat()
    data = {
        "date": stamp, "model": model, "attempts": attempts, "summary": summary,
        "results": [asdict(a) for a in results],
    }  # fmt: skip
    (reports / "demo-results.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    body = [
        "# Compliance review demo: human approval with a real model\n",
        f"Date {stamp}. Agents on `{model}` (Ollama), {attempts} attempts per path.\n",
        f"Success rate: approve path {summary['approve']}, deny path {summary['deny']}.\n",
    ]
    failures = [a for a in results if not a.ok]
    if failures:
        body += ["Failures (kept, not hidden):\n", *(f"- {a.path}: {a.reason}" for a in failures)]
    for path in ("approve", "deny"):
        body.append(
            transcripts.get(path, f"## {path.capitalize()} path\n\nNo successful attempt.\n")
        )
    (reports / "demo-transcript.md").write_text("\n".join(body) + "\n", encoding="utf-8")
    return 0 if all(a.ok for a in results) else 1
