"""MetricsStore in memory: the last N calls of each model, summarised on demand."""

from __future__ import annotations

import threading
from collections import defaultdict, deque
from collections.abc import Mapping

from genai_platform.domain.routing import ModelMetrics

_Sample = tuple[float, bool, int, int]  # latency ms, ok, input tokens, output tokens


class InMemoryMetrics:
    """shortcut: per process and lost on restart, so a replica routes on what it saw itself; the AWS
    counterpart (CloudWatch metrics) arrives with the observability slice behind the same port."""

    def __init__(self, window: int = 50) -> None:
        self._samples: defaultdict[str, deque[_Sample]] = defaultdict(lambda: deque(maxlen=window))
        self._lock = threading.Lock()

    def record(
        self,
        model: str,
        *,
        latency_ms: float,
        ok: bool,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        with self._lock:
            self._samples[model].append((latency_ms, ok, input_tokens, output_tokens))

    def snapshot(self) -> Mapping[str, ModelMetrics]:
        with self._lock:
            held = {m: list(s) for m, s in self._samples.items()}
        out = {}
        for model, samples in held.items():
            good = [s for s in samples if s[1]]
            out[model] = ModelMetrics(
                samples=len(samples),
                error_rate=(len(samples) - len(good)) / len(samples),
                latency_ms=sum(s[0] for s in good) / len(good) if good else 0.0,
                input_tokens=sum(s[2] for s in samples),
                output_tokens=sum(s[3] for s in samples),
            )
        return out
