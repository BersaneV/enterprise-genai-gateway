"""Slice 4: a cancel reaches the agents promptly. The oracle only checks the final status, which a
run that ignored the cancel would also report once it hit its turn limit; this checks the time."""

from __future__ import annotations

import threading
import time
from typing import Any

from doubles_agents import Call, Say, ScriptedModel, stack

from genai_platform.domain.agents import Limits, ReviewTask, RunStatus


def test_a_cancel_stops_the_agents_within_a_turn_not_at_their_limit() -> None:
    models = {
        "supervisor": ScriptedModel(
            [Call("research", {"input": "again"}, delay=0.3)], repeat_last=True
        ),
        "researcher": ScriptedModel([Say("nothing new", delay=0.3)], repeat_last=True),
    }
    with stack() as s:
        runtime = s.runtime(models)
        result: dict[str, Any] = {}
        task = ReviewTask(
            "r1",
            "s1",
            "Does the password standard meet AC-7?",
            Limits(turns=50, timeout_seconds=120),
        )
        worker = threading.Thread(target=lambda: result.update(outcome=runtime.start(task)))
        worker.start()
        deadline = time.monotonic() + 10
        while not models["supervisor"].calls and time.monotonic() < deadline:
            time.sleep(0.02)
        cancelled_at = time.monotonic()
        runtime.cancel("r1")
        worker.join(timeout=20)
        assert not worker.is_alive()
        assert result["outcome"].status is RunStatus.CANCELLED
        assert time.monotonic() - cancelled_at < 5, "the run went on after the cancel"
        assert len(models["supervisor"].calls) < 10
