# ruff: noqa: PT018
"""Slice 4 review residue: a cancel that arrives while the agents are being built releases the MCP
clients; a marker for a start that never comes does not leak; a cancel is not overwritten by a
failure that raced it."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from doubles_agents import FakeRuntime, Say, ScriptedModel, stack

from genai_platform.application.reviews import ReviewService
from genai_platform.domain.agents import (
    ApprovalDecision,
    Limits,
    ReviewTask,
    RunOutcome,
    RunStatus,
    StopReason,
)
from genai_platform.infrastructure import strands_runtime
from genai_platform.infrastructure.local.memory import InMemoryAuditLog


def test_a_cancel_during_build_stops_the_run_and_releases_both_mcp_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = {"supervisor": ScriptedModel([Say("must never be asked")])}
    stopped: list[Any] = []
    real_stop = strands_runtime._stop

    def spy(clients: list[Any]) -> None:
        stopped.extend(clients)
        real_stop(clients)

    monkeypatch.setattr(strands_runtime, "_stop", spy)
    with stack() as s:
        runtime = s.runtime(models)
        built: list[Any] = []
        real_build = runtime._build

        def build(task: ReviewTask) -> Any:
            run = real_build(task)  # the clients are connected and the agents exist...
            built.append(run)
            runtime.cancel(task.run_id)  # ...when the cancel arrives, before start() registers it
            return run

        runtime._build = build
        outcome = runtime.start(ReviewTask("r1", "s1", "Does the standard meet AC-7?", Limits()))
        assert (outcome.status, outcome.stop_reason) == (RunStatus.CANCELLED, StopReason.CANCELLED)
        assert models["supervisor"].calls == [], "the model was called after the cancel"
        assert runtime.active_runs() == set() and runtime.precancelled_runs() == set()
        assert len(built[0].clients) == 2 and stopped == built[0].clients, "clients not released"


def test_a_review_cancelled_before_start_leaves_no_marker_in_the_runtime() -> None:
    models = {"supervisor": ScriptedModel([Say("must never be asked")])}
    with stack() as s:
        runtime = s.runtime(models)
        service = ReviewService(runtime=runtime, audit=s.audit)
        review = service.create("Does the standard meet AC-7?")
        service.cancel(review.id)
        assert runtime.precancelled_runs() == {review.id}  # start() is expected to consume it
        assert service.run(review.id).status is RunStatus.CANCELLED  # ...and it never comes
        assert runtime.precancelled_runs() == set()


def test_cancelling_a_finished_review_does_not_reach_the_runtime() -> None:
    runtime = FakeRuntime()
    service = ReviewService(runtime=runtime, audit=InMemoryAuditLog())
    review = service.create("q")
    paused = service.run(review.id)
    approval = paused.approvals[0].id
    service.decide(approval, approved=True, decided_by="ana")
    assert service.get(review.id).status is RunStatus.COMPLETED
    assert service.cancel(review.id).status is RunStatus.COMPLETED
    assert runtime.cancelled == [], "a marker for a run that already ended would never be consumed"


class _FailsAfterCancel(FakeRuntime):
    def __init__(self) -> None:
        super().__init__()
        self.entered, self.release = threading.Event(), threading.Event()

    def start(self, task: ReviewTask) -> RunOutcome:
        self.entered.set()
        self.release.wait(10)
        raise RuntimeError("model server went away while stopping")

    def resume(self, run_id: str, decisions: Any) -> RunOutcome:
        raise AssertionError(f"unexpected resume {run_id} {decisions!r} {ApprovalDecision}")


def test_a_cancel_is_not_overwritten_by_the_failure_that_raced_it() -> None:
    runtime = _FailsAfterCancel()
    service = ReviewService(runtime=runtime, audit=InMemoryAuditLog())
    review = service.create("q")
    result: dict[str, Any] = {}
    worker = threading.Thread(target=lambda: result.update(done=service.run(review.id)))
    worker.start()
    assert runtime.entered.wait(10)
    assert service.cancel(review.id).status is RunStatus.CANCELLED
    runtime.release.set()
    worker.join(10)
    assert result["done"].status is RunStatus.CANCELLED
    assert service.get(review.id).status is RunStatus.CANCELLED
    assert service.get(review.id).error == ""
