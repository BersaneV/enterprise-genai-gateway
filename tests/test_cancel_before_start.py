# ruff: noqa: PT018
"""Slice 4 review: cancelling a review that has not started must keep it from ever running."""

from __future__ import annotations

from doubles_agents import FakeRuntime, Say, ScriptedModel, stack

from genai_platform.application.reviews import ReviewService
from genai_platform.domain.agents import Limits, ReviewTask, RunStatus, StopReason
from genai_platform.infrastructure.local.memory import InMemoryAuditLog


def test_the_service_does_not_run_a_review_cancelled_before_it_began() -> None:
    runtime, audit = FakeRuntime(), InMemoryAuditLog()
    service = ReviewService(runtime=runtime, audit=audit)
    review = service.create("q")
    service.cancel(review.id)
    done = service.run(review.id)
    assert done.status is RunStatus.CANCELLED and runtime.started == []
    assert "review_started" not in [e.kind for e in audit.find(review.id)]


def test_the_runtime_refuses_a_run_cancelled_before_start() -> None:
    models = {"supervisor": ScriptedModel([Say("must never be asked")])}
    with stack() as s:
        runtime = s.runtime(models)
        runtime.cancel("r1")
        outcome = runtime.start(ReviewTask("r1", "s1", "Does the standard meet AC-7?", Limits()))
        assert (outcome.status, outcome.stop_reason) == (RunStatus.CANCELLED, StopReason.CANCELLED)
        assert models["supervisor"].calls == [] and runtime.active_runs() == set()
        assert s.audit.find("r1") == []


def test_create_cancel_run_end_to_end_leaves_no_tool_call_after_the_cancel() -> None:
    models = {"supervisor": ScriptedModel([Say("must never be asked")])}
    with stack() as s:
        service = ReviewService(runtime=s.runtime(models), audit=s.audit)
        review = service.create("Does the standard meet AC-7?")
        service.cancel(review.id)
        assert service.run(review.id).status is RunStatus.CANCELLED
        kinds = [e.kind for e in s.audit.find(review.id)]
        assert kinds == ["review_cancelled"] and models["supervisor"].calls == []
