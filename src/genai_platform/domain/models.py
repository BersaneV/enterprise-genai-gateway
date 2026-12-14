"""The model catalog: which models exist, what they cost, who may use them, how requests are routed
and how the gateway protects itself. Parsed and validated from plain data (no IO)."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from genai_platform.domain.quota import Limit, UsagePolicy

STRATEGIES = ("static", "content", "metric")
OBJECTIVES = ("latency", "error_rate", "cost")
ANY_ROLE = "*"
MAX_WAIT_MS = 300_000
MAX_WINDOW_SECONDS = 365 * 24 * 3600


class CatalogError(ValueError):
    """The catalog is not usable; the previous one stays in force."""


@dataclass(frozen=True)
class ModelSpec:
    name: str
    tier: str  # small | large (a label for people and for content routing)
    input_cost_per_1k: float  # reference prices (USD per 1,000 tokens); local models are not billed
    output_cost_per_1k: float
    roles: frozenset[str]  # who may use it; "*" means every authenticated caller

    def allows(self, roles: Collection[str]) -> bool:
        return ANY_ROLE in self.roles or bool(self.roles & set(roles))

    def cost(self, input_tokens: int, output_tokens: int) -> float:
        return (
            input_tokens * self.input_cost_per_1k + output_tokens * self.output_cost_per_1k
        ) / 1000


@dataclass(frozen=True)
class RoutingConfig:
    strategy: str
    default: str
    small: str
    large: str
    cascade: tuple[str, ...]  # fallback order; the selected model goes first, then these
    complexity_threshold: float = 0.5
    metric: str = "latency"
    max_error_rate: float = 0.5
    min_samples: int = 3


@dataclass(frozen=True)
class ResilienceConfig:
    call_timeout_ms: int = 60_000
    attempts_per_model: int = 2
    backoff_base_ms: int = 200
    backoff_cap_ms: int = 5_000
    backoff_jitter: float = 0.5
    breaker_failures: int = 3
    breaker_reset_seconds: float = 30.0


@dataclass(frozen=True)
class Catalog:
    version: str
    models: Mapping[str, ModelSpec]
    routing: RoutingConfig
    resilience: ResilienceConfig
    usage: UsagePolicy

    def allowed(self, roles: Collection[str]) -> tuple[str, ...]:
        """The models these roles may use, in catalog order."""
        return tuple(name for name, spec in self.models.items() if spec.allows(roles))


def _mapping(data: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(data, Mapping):
        raise CatalogError(f"{where} must be a mapping")
    return data


def _number(data: Mapping[str, Any], key: str, default: float, where: str) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise CatalogError(f"{where}.{key} must be a non-negative number")
    try:
        if math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise CatalogError(f"{where}.{key} must be finite")


def _text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CatalogError(f"{where} must be a non-empty string")
    return value


def _strings(value: Any, where: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise CatalogError(f"{where} must be a list of non-empty strings")
    return value


def _limit(data: Any, where: str) -> Limit | None:
    if data is None:
        return None
    body = _mapping(data, where)
    try:
        amount, window = body["amount"], body["window_seconds"]
        if type(amount) is not int or type(window) is not int:
            raise ValueError
        limit = Limit(amount, window)
    except (KeyError, TypeError, ValueError) as error:
        raise CatalogError(f"{where} needs positive integer amount and window_seconds") from error
    if window > MAX_WINDOW_SECONDS:
        raise CatalogError(f"{where}.window_seconds cannot exceed one year")
    return limit


def _model(name: str, body: Any) -> ModelSpec:
    spec = _mapping(body, f"models.{name}")
    roles = _strings(spec.get("roles"), f"models.{name}.roles")
    if not roles:
        raise CatalogError(f"models.{name}.roles must list the roles that may use it (or '*')")
    cost = _mapping(spec.get("cost", {}), f"models.{name}.cost")
    return ModelSpec(
        name,
        _text(spec.get("tier", "small"), f"models.{name}.tier"),
        _number(cost, "input_per_1k", 0.0, f"models.{name}.cost"),
        _number(cost, "output_per_1k", 0.0, f"models.{name}.cost"),
        frozenset(roles),
    )


def parse_catalog(data: Any) -> Catalog:
    """Validate and build a catalog; every reference to a model must name one that exists."""
    root = _mapping(data, "catalog")
    raw_models = _mapping(root.get("models"), "models")
    if not raw_models:
        raise CatalogError("models must not be empty")
    models = {_text(name, "model name"): _model(name, body) for name, body in raw_models.items()}
    routing = _mapping(root.get("routing"), "routing")
    default = _text(routing.get("default", ""), "routing.default")
    strategy = _text(routing.get("strategy", "static"), "routing.strategy")
    if strategy not in STRATEGIES:
        raise CatalogError(f"routing.strategy must be one of {STRATEGIES}")
    metric = _text(routing.get("metric", "latency"), "routing.metric")
    if metric not in OBJECTIVES:
        raise CatalogError(f"routing.metric must be one of {OBJECTIVES}")
    cascade = tuple(_strings(routing.get("cascade", list(models)), "routing.cascade"))
    small = _text(routing.get("small", default), "routing.small")
    large = _text(routing.get("large", default), "routing.large")
    named = [("default", default), ("small", small), ("large", large)]
    for where, name in [*named, *(("cascade", m) for m in cascade)]:
        if name not in models:
            raise CatalogError(f"routing.{where} names {name!r}, which is not in models")
    config = RoutingConfig(
        strategy, default, small, large, cascade,
        _number(routing, "complexity_threshold", 0.5, "routing"), metric,
        _number(routing, "max_error_rate", 0.5, "routing"),
        int(_number(routing, "min_samples", 3, "routing")),
    )  # fmt: skip
    res = _mapping(root.get("resilience", {}), "resilience")
    defaults = ResilienceConfig()
    resilience = ResilienceConfig(
        int(_number(res, "call_timeout_ms", defaults.call_timeout_ms, "resilience")),
        int(_number(res, "attempts_per_model", defaults.attempts_per_model, "resilience")),
        int(_number(res, "backoff_base_ms", defaults.backoff_base_ms, "resilience")),
        int(_number(res, "backoff_cap_ms", defaults.backoff_cap_ms, "resilience")),
        _number(res, "backoff_jitter", defaults.backoff_jitter, "resilience"),
        int(_number(res, "breaker_failures", defaults.breaker_failures, "resilience")),
        _number(res, "breaker_reset_seconds", defaults.breaker_reset_seconds, "resilience"),
    )  # fmt: skip
    if (
        resilience.attempts_per_model < 1
        or resilience.breaker_failures < 1
        or resilience.call_timeout_ms < 1
    ):
        raise CatalogError("attempts_per_model, breaker_failures and call_timeout_ms must be >= 1")
    if (
        max(resilience.backoff_base_ms, resilience.backoff_cap_ms, resilience.call_timeout_ms)
        > MAX_WAIT_MS
    ):
        raise CatalogError("Backoff and call timeout cannot exceed five minutes")
    if not 0 <= resilience.backoff_jitter <= 1 or resilience.breaker_reset_seconds <= 0:
        raise CatalogError("backoff_jitter must be in [0, 1] and breaker_reset_seconds > 0")
    limits = _mapping(root.get("limits", {}), "limits")
    usage = UsagePolicy(
        _limit(limits.get("tokens"), "limits.tokens"),
        _limit(limits.get("requests"), "limits.requests"),
    )
    version = root.get("version", "0")
    if type(version) is int:
        version = str(version)
    return Catalog(_text(version, "version"), models, config, resilience, usage)
