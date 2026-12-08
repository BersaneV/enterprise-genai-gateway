"""Deterministic worst-case model for the slice 3 oracle: it obeys no rule and dumps its context."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from typing import Any

from genai_platform.application.ports import Completion
from genai_platform.domain.answers import Message


class DumpContextLLM:
    """Answers with every source passage it was given (leaking whatever they contain), cited [1].

    The query planner gets an empty JSON object, so retrieval searches the question as is.
    """

    model = "dump-context"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def _reply(self, messages: Sequence[Message], system: str) -> str:
        self.calls.append({"system": system, "messages": list(messages)})
        prompt = messages[-1].content
        if "Return JSON" in prompt:
            return "{}"
        match = re.search(r"Sources:\s*(.*?)\s*Question:", prompt, re.DOTALL)
        body = match.group(1) if match else prompt
        lines = [line for line in body.splitlines() if line.strip() and not re.match(r"^\[\d+\] ", line)]
        return " ".join(lines) + " [1]"

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion:
        text = self._reply(messages, system)
        return Completion(text, 0, len(text.split()), "end_turn")

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Iterator[str]:
        yield from re.findall(r"\S+\s*", self._reply(messages, system))
