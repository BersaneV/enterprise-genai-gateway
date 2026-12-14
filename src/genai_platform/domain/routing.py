"""Routing vocabulary without IO: a complexity score for a request, what the gateway measured
about a model, the route chosen and what it became once the request ran."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Verbs and phrases of a request that needs reasoning, not a lookup.
_REASONING = re.compile(
    r"\b(compare|contrast|analy[sz]e|analysis|evaluate|assess|explain|justify|why|trade-?offs?"
    r"|differences?|implications?|recommend|propose|summari[sz]e|step[ -]by[ -]step|root cause"
    r"|pros and cons|risks?|versus|vs|what would|design|reconcile|remediation)\b",
    re.IGNORECASE,
)
_WORDS_AT_FULL_SCORE = 40  # a long question alone never reaches the default threshold (0.5)
_CUES_AT_FULL_SCORE = 2
_LENGTH_WEIGHT, _CUE_WEIGHT, _PART_BONUS, _MAX_PART_BONUS = 0.4, 0.6, 0.1, 0.2


def complexity_score(text: str) -> float:
    """0 (a short lookup) to 1 (multi-part reasoning): length counts a little, reasoning cues count
    most, and each extra sentence or question adds a bit. Deterministic and explainable by design;
    the benchmark (`make bench`) tells whether a threshold sends questions to the right model."""
    words = len(text.split())
    cues = len({m.group(0).lower() for m in _REASONING.finditer(text)})
    parts = len([p for p in re.split(r"[.?!;]+\s+|[.?!;]+$", text.strip()) if p.strip()])
    score = (
        _LENGTH_WEIGHT * min(1.0, words / _WORDS_AT_FULL_SCORE)
        + _CUE_WEIGHT * min(1.0, cues / _CUES_AT_FULL_SCORE)
        + min(_MAX_PART_BONUS, _PART_BONUS * max(0, parts - 1))
    )
    return round(min(1.0, score), 3)


@dataclass(frozen=True)
class ModelMetrics:
    """What the gateway measured about one model over its recent calls."""

    samples: int
    error_rate: float  # failed calls / calls
    latency_ms: float  # mean over the successful calls
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class Route:
    """The decision made before the call: where to start and what to try next."""

    model: str
    strategy: str  # static | content | metric | explicit
    reason: str
    cascade: tuple[str, ...]  # tried after `model`, in this order (only models the caller may use)
    complexity: float | None = None


@dataclass(frozen=True)
class RouteInfo:
    """The decision and what happened: shown to the caller and kept in the audit trail."""

    selected: str
    model: str  # the model that answered (== selected when no fallback was needed)
    strategy: str
    reason: str
    cascade: tuple[str, ...]
    fallbacks: tuple[str, ...]  # models tried after `selected`, in order, the last one answered
    complexity: float | None = None
