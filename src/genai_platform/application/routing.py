"""The three routers of the gateway: static (always the default), by content (a complexity score
sends short lookups to the small model and reasoning requests to the large one) and by metric (the
model that measures best on latency, error rate or cost). Each only considers models the caller may
use and says why it chose."""

from __future__ import annotations

from collections.abc import Mapping

from genai_platform.application.ports import ModelRouter, RouteRequest
from genai_platform.domain.models import Catalog
from genai_platform.domain.routing import ModelMetrics, Route, complexity_score


def _cascade(catalog: Catalog, request: RouteRequest, selected: str) -> tuple[str, ...]:
    return tuple(m for m in catalog.routing.cascade if m in request.allowed and m != selected)


def _usable(catalog: Catalog, request: RouteRequest, wanted: str) -> tuple[str, str]:
    """`wanted` when the caller may use it, else the first permitted model of the cascade (then of
    the catalog), with the sentence that explains the substitution."""
    if wanted in request.allowed:
        return wanted, ""
    for name in (*catalog.routing.cascade, *request.allowed):
        if name in request.allowed:
            return name, f"{wanted} is not permitted for your roles, so {name} was used. "
    raise AssertionError("the gateway refuses a caller with no permitted model before routing")


class StaticRouter:
    def route(
        self, catalog: Catalog, request: RouteRequest, metrics: Mapping[str, ModelMetrics]
    ) -> Route:
        model, note = _usable(catalog, request, catalog.routing.default)
        reason = f"{note}static routing: the catalog default".strip()
        return Route(model, "static", reason, _cascade(catalog, request, model))


class ContentRouter:
    def route(
        self, catalog: Catalog, request: RouteRequest, metrics: Mapping[str, ModelMetrics]
    ) -> Route:
        cfg = catalog.routing
        score = complexity_score(request.text)
        complex_ = score >= cfg.complexity_threshold
        wanted = cfg.large if complex_ else cfg.small
        model, note = _usable(catalog, request, wanted)
        kind = "complex" if complex_ else "simple"
        op = ">=" if complex_ else "<"
        limit = f"{cfg.complexity_threshold:.2f}"
        reason = f"{note}{kind} request (complexity {score:.2f} {op} {limit})"
        return Route(model, "content", reason, _cascade(catalog, request, model), score)


class MetricRouter:
    def route(
        self, catalog: Catalog, request: RouteRequest, metrics: Mapping[str, ModelMetrics]
    ) -> Route:
        cfg = catalog.routing
        measured = {
            name: m
            for name in request.allowed
            if (m := metrics.get(name)) is not None
            and m.samples >= cfg.min_samples
            and m.error_rate <= cfg.max_error_rate
        }
        if not measured:
            model, note = _usable(catalog, request, cfg.default)
            reason = f"{note}metric routing: no measurements yet for the permitted models, default"
            return Route(model, "metric", reason.strip(), _cascade(catalog, request, model))

        def price(name: str) -> float:
            spec = catalog.models[name]
            return spec.input_cost_per_1k + spec.output_cost_per_1k

        ranks = {
            "latency": lambda n: (measured[n].latency_ms, measured[n].error_rate),
            "error_rate": lambda n: (measured[n].error_rate, measured[n].latency_ms),
            "cost": lambda n: (price(n), measured[n].latency_ms),
        }
        best = min(measured, key=ranks[cfg.metric])
        m = measured[best]
        detail = {
            "latency": f"lowest measured latency ({m.latency_ms:.0f} ms)",
            "error_rate": f"lowest measured error rate ({m.error_rate:.0%})",
            "cost": f"lowest price among healthy models (${price(best) * 1000:.2f}/M tokens)",
        }[cfg.metric]
        reason = f"metric routing: {detail} over {m.samples} calls"
        return Route(best, "metric", reason, _cascade(catalog, request, best))


ROUTERS: Mapping[str, ModelRouter] = {
    "static": StaticRouter(),
    "content": ContentRouter(),
    "metric": MetricRouter(),
}
