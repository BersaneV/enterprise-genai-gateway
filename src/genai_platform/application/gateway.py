"""ModelGateway: the one door to the language models. For each request it checks the caller's
roles, spends the rate limit, checks the token quota, routes (static, by content, by metric) and
hands back a provider-shaped object (`RoutedCall`) that calls the chosen model with a deadline,
retries with backoff, skips models whose circuit breaker is open, falls back along the cascade and
meters tokens and latency. Every rule reads the catalog in force at the moment of the request."""

from __future__ import annotations

import threading
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import replace
from typing import Any, cast

from genai_platform.application.ports import (
    AccessDeniedError,
    AuditLog,
    Clock,
    Completion,
    LLMError,
    LLMProvider,
    LLMTimeoutError,
    MetricsStore,
    ModelCatalog,
    ModelRouter,
    ProviderRegistry,
    QuotaExceededError,
    QuotaStore,
    RateLimitedError,
    RouteRequest,
    UnknownModelError,
)
from genai_platform.application.routing import ROUTERS
from genai_platform.domain.answers import Message, estimate_tokens, prompt_tokens
from genai_platform.domain.cache import fingerprint
from genai_platform.domain.governance import AuditEvent
from genai_platform.domain.identity import Principal
from genai_platform.domain.models import Catalog, ResilienceConfig
from genai_platform.domain.quota import retry_after
from genai_platform.domain.resilience import BreakerState, CircuitBreaker, backoff_delay
from genai_platform.domain.routing import Route, RouteInfo

RESERVE_OUTPUT_TOKENS = 512  # what a request reserves for its answers on top of its question


class AllModelsFailedError(LLMError):
    """Every model the caller may use failed, timed out or had its circuit open."""


class ModelGateway:
    def __init__(  # noqa: PLR0913 - ports, keyword-only
        self,
        *,
        catalog: ModelCatalog,
        providers: ProviderRegistry,
        quota: QuotaStore,
        metrics: MetricsStore,
        clock: Clock,
        audit: AuditLog | None = None,
        routers: Mapping[str, ModelRouter] = ROUTERS,
        max_concurrent_calls: int = 32,
    ) -> None:
        self._catalog, self._providers, self._quota, self._metrics = (
            catalog,
            providers,
            quota,
            metrics,
        )
        self._clock, self._audit, self._routers = clock, audit, routers
        # A call that exceeds its deadline cannot be killed, only abandoned: it finishes in the
        # background and its result is dropped, so the pool is what bounds the abandoned ones.
        self._pool = ThreadPoolExecutor(
            max_workers=max_concurrent_calls, thread_name_prefix="gateway"
        )
        self._breakers: dict[str, tuple[tuple[int, float], CircuitBreaker]] = {}
        self._lock = threading.Lock()

    # --- before the call ------------------------------------------------------------------------

    def open(
        self, principal: Principal, text: str, *, model: str | None = None, fallback: bool = True
    ) -> RoutedCall:
        """Admit one request: RBAC, rate limit, token quota, then the route. Raises
        AccessDeniedError (403), RateLimitedError / QuotaExceededError (429), UnknownModelError.
        `fallback=False` pins the call to the chosen model (a benchmark must not be answered by
        another one)."""
        catalog = self._catalog.current()
        allowed = catalog.allowed(principal.roles)
        route = self._route(catalog, principal, text, model, allowed)
        if not fallback:
            route = replace(route, cascade=())
        self._spend_request(catalog, principal)
        reserved, at = self._reserve_tokens(catalog, principal, text)
        return RoutedCall(self, catalog, principal, route, reserved, at)

    def breaker_state(self, model: str) -> BreakerState:
        return self._breaker(model, self._catalog.current().resilience).state

    def _route(
        self,
        catalog: Catalog,
        principal: Principal,
        text: str,
        model: str | None,
        allowed: tuple[str, ...],
    ) -> Route:
        if model is not None:
            if model not in catalog.models:
                raise UnknownModelError(
                    f"unknown model {model!r}; the catalog has {sorted(catalog.models)}"
                )
            if model not in allowed:
                self._deny(
                    principal,
                    "model",
                    model,
                    f"model {model!r} is not available to role(s) {_roles(principal)}",
                )
            cascade = tuple(m for m in catalog.routing.cascade if m in allowed and m != model)
            return Route(model, "explicit", "the request named this model", cascade)
        if not allowed:
            self._deny(
                principal, "model", "*", f"no model is available to role(s) {_roles(principal)}"
            )
        router = self._routers[catalog.routing.strategy]
        return router.route(catalog, RouteRequest(text, allowed), self._metrics.snapshot())

    def _deny(self, principal: Principal, kind: str, resource: str, message: str) -> None:
        self.record_denial(principal, kind, resource, message)
        raise AccessDeniedError(message, kind=kind, resource=resource)

    def record_denial(self, principal: Principal, kind: str, resource: str, message: str) -> None:
        if self._audit:
            detail = {"kind": kind, "resource": resource, "roles": sorted(principal.roles)}
            self._audit.record(AuditEvent("access_denied", principal.subject, message, detail))

    def _spend_request(self, catalog: Catalog, principal: Principal) -> None:
        limit = catalog.usage.requests
        if limit is None:
            return
        now = self._clock.now()
        count = self._quota.add(
            f"requests:{principal.subject}", 1, window_seconds=limit.window_seconds, now=now
        )
        if count > limit.amount:
            wait = retry_after(now, limit.window_seconds)
            message = (
                f"rate limit exceeded: {limit.amount} requests per {limit.window_seconds} s;"
                f" retry in {wait} s"
            )
            self._limit_hit(principal, "requests", message)
            raise RateLimitedError(message, retry_after=wait, kind="requests")

    def _reserve_tokens(
        self, catalog: Catalog, principal: Principal, text: str
    ) -> tuple[int, float]:
        """Admit against the token quota atomically: the request reserves an estimate first and is
        refused when what was already counted (spent or reserved) has reached the limit, so
        parallel requests cannot all pass on the same stale total. The reservation is settled
        against real usage as calls finish and its remainder is released by `RoutedCall.close`.
        A request admitted just under the limit may still overrun it by its own size (one request
        of slack, by design: the quota is checked before the call, billed after it)."""
        limit = catalog.usage.tokens
        if limit is None:
            return 0, 0.0
        now = self._clock.now()
        key = f"tokens:{principal.subject}"
        amount = estimate_tokens(text) + RESERVE_OUTPUT_TOKENS
        total = self._quota.add(key, amount, window_seconds=limit.window_seconds, now=now)
        before = total - amount
        if before >= limit.amount:
            self._quota.add(key, -amount, window_seconds=limit.window_seconds, now=now)
            wait = retry_after(now, limit.window_seconds)
            message = (
                f"token quota exhausted: {before} of {limit.amount} tokens used in this"
                f" {limit.window_seconds} s window; retry in {wait} s"
            )
            self._limit_hit(principal, "tokens", message)
            raise QuotaExceededError(message, retry_after=wait, kind="tokens")
        return amount, now

    def _hold(self, call: RoutedCall, estimate: int) -> None:
        """Before a model call, hold what it is expected to use, so parallel requests see it. No
        refusal here (the request was admitted); `close` releases what the call did not use."""
        limit = call.catalog.usage.tokens
        if limit is None or estimate <= call.reserved:
            return
        self._quota.add(
            f"tokens:{call.principal.subject}",
            estimate - call.reserved,
            window_seconds=limit.window_seconds,
            now=call.reserved_at,
        )
        call.reserved = estimate

    def _limit_hit(self, principal: Principal, kind: str, message: str) -> None:
        if self._audit:
            self._audit.record(
                AuditEvent("limit_exceeded", principal.subject, message, {"kind": kind})
            )

    def _settle(self, call: RoutedCall, tokens: int) -> None:
        """Bill real usage: first against the request's reservation, the excess on top of it."""
        limit = call.catalog.usage.tokens
        if limit is None or tokens <= 0:
            return
        absorbed = min(tokens, call.reserved)
        call.reserved -= absorbed
        if tokens > absorbed:
            self._quota.add(
                f"tokens:{call.principal.subject}",
                tokens - absorbed,
                window_seconds=limit.window_seconds,
                now=self._clock.now(),
            )

    def close(self, call: RoutedCall) -> None:
        """Release what the request reserved and did not use (a failed or short request)."""
        limit = call.catalog.usage.tokens
        if limit is not None and call.reserved > 0:
            self._quota.add(
                f"tokens:{call.principal.subject}",
                -call.reserved,
                window_seconds=limit.window_seconds,
                now=call.reserved_at,
            )
        call.reserved = 0

    # --- the call -------------------------------------------------------------------------------

    def _breaker(self, model: str, cfg: ResilienceConfig) -> CircuitBreaker:
        shape = (cfg.breaker_failures, cfg.breaker_reset_seconds)
        with self._lock:
            held = self._breakers.get(model)
            if (
                held is None or held[0] != shape
            ):  # a reloaded catalog with other thresholds starts fresh
                held = (
                    shape,
                    CircuitBreaker(
                        failure_threshold=shape[0],
                        reset_seconds=shape[1],
                        clock=self._clock.monotonic,
                    ),
                )
                self._breakers[model] = held
            return held[1]

    def _with_deadline[T](self, work: Callable[[], T], cfg: ResilienceConfig, model: str) -> T:
        future = self._pool.submit(work)
        try:
            return future.result(cfg.call_timeout_ms / 1000)
        except FutureTimeout:
            future.cancel()
            raise LLMTimeoutError(f"{model}: no answer in {cfg.call_timeout_ms} ms") from None

    def _walk(
        self,
        call: RoutedCall,
        attempt_model: Callable[[str, CircuitBreaker, ResilienceConfig], Any],
    ) -> Any:
        """Try the selected model then the cascade; `attempt_model` returns the result or raises."""
        cfg = call.catalog.resilience
        failures: list[str] = []
        for model in (call.route.model, *call.route.cascade):
            breaker = self._breaker(model, cfg)
            if not breaker.allow():
                failures.append(f"{model}: circuit open")
                continue
            if model != call.route.model:
                call.tried[model] = None
            for attempt in range(cfg.attempts_per_model):
                if attempt:
                    self._clock.sleep(
                        backoff_delay(
                            attempt - 1,
                            base=cfg.backoff_base_ms / 1000,
                            cap=cfg.backoff_cap_ms / 1000,
                            jitter=cfg.backoff_jitter,
                            seed=model,
                        )
                    )
                try:
                    result = attempt_model(model, breaker, cfg)
                except Exception as error:
                    failures.append(f"{model}: {error}")
                    if breaker.state is BreakerState.OPEN:
                        break  # the model just tripped: more attempts would only add to the damage
                    continue
                call.model = model
                return result
        raise AllModelsFailedError("no model answered: " + "; ".join(failures))

    def complete(
        self,
        call: RoutedCall,
        messages: Sequence[Message],
        system: str,
        max_tokens: int,
        temperature: float,
    ) -> Completion:
        def attempt(model: str, breaker: CircuitBreaker, cfg: ResilienceConfig) -> Completion:
            provider = self._providers.provider(model)
            started = self._clock.monotonic()
            try:
                done = self._with_deadline(
                    lambda: provider.complete(
                        messages, system=system, max_tokens=max_tokens, temperature=temperature
                    ),
                    cfg,
                    model,
                )
            except Exception:
                breaker.record_failure()
                self._metrics.record(
                    model, latency_ms=(self._clock.monotonic() - started) * 1000, ok=False
                )
                raise
            breaker.record_success()
            self._metrics.record(
                model,
                latency_ms=(self._clock.monotonic() - started) * 1000,
                ok=True,
                input_tokens=done.input_tokens,
                output_tokens=done.output_tokens,
            )
            self._settle(call, done.input_tokens + done.output_tokens)
            return done

        self._hold(call, prompt_tokens(system, messages) + max_tokens)
        result: Completion = self._walk(call, attempt)
        return result

    def stream(
        self,
        call: RoutedCall,
        messages: Sequence[Message],
        system: str,
        max_tokens: int,
        temperature: float,
    ) -> Generator[str, None, str | None]:
        """Fall back until the first chunk arrives; after that the words are out and a failure is
        reported, not hidden behind another model. Returns what the provider's stream returned."""
        started: dict[str, float] = {}

        def attempt(
            model: str, breaker: CircuitBreaker, cfg: ResilienceConfig
        ) -> tuple[Iterator[str], str | None]:
            provider = self._providers.provider(model)
            started[model] = self._clock.monotonic()
            chunks = provider.stream(
                messages, system=system, max_tokens=max_tokens, temperature=temperature
            )
            try:
                first = self._with_deadline(lambda: next(chunks, None), cfg, model)
            except Exception:
                breaker.record_failure()
                self._metrics.record(
                    model, latency_ms=(self._clock.monotonic() - started[model]) * 1000, ok=False
                )
                raise
            return chunks, first

        self._hold(call, prompt_tokens(system, messages) + max_tokens)
        chunks, first = self._walk(call, attempt)
        model = call.model
        breaker = self._breaker(model, call.catalog.resilience)
        produced, failed, stop = 0, False, None
        sent = prompt_tokens(system, messages)
        try:
            if first is not None:
                produced += len(first)
                yield first
            while True:
                try:
                    chunk = next(chunks)
                except StopIteration as end:
                    stop = cast("str | None", end.value)
                    break
                produced += len(chunk)
                yield chunk
        except Exception as error:
            failed = True
            breaker.record_failure()
            self._metrics.record(
                model, latency_ms=(self._clock.monotonic() - started[model]) * 1000, ok=False
            )
            if isinstance(error, LLMError):
                raise
            raise LLMError(f"{model}: {error}") from error
        finally:
            # also when the client closes the stream early (GeneratorExit): what was delivered is
            # billed and measured, and the model, which was answering, counts as working.
            out_tokens = -(-produced // 4)  # estimated: ~4 characters per token
            if not failed:
                breaker.record_success()
                self._metrics.record(
                    model,
                    latency_ms=(self._clock.monotonic() - started[model]) * 1000,
                    ok=True,
                    input_tokens=sent,
                    output_tokens=out_tokens,
                )
            self._settle(call, sent + out_tokens)
        return stop


def _roles(principal: Principal) -> str:
    return ", ".join(sorted(principal.roles)) or "(none)"


class RoutedCall:
    """An LLMProvider for one admitted request. `model` is the one that last answered."""

    def __init__(  # noqa: PLR0913, PLR0917 - what the gateway admitted
        self,
        gateway: ModelGateway,
        catalog: Catalog,
        principal: Principal,
        route: Route,
        reserved: int = 0,
        reserved_at: float = 0.0,
    ) -> None:
        self._gateway = gateway
        self.catalog, self.principal, self.route = catalog, principal, route
        self.reserved, self.reserved_at = reserved, reserved_at  # token quota held for this request
        self.model: str = route.model  # the one that last answered
        self.tried: dict[str, None] = {}  # models attempted after the selected one, in order

    @property
    def variant(self) -> str:
        """What about this admission can change an answer: the catalog in force and a model asked
        for by name. Part of the answer cache scope."""
        asked = self.route.model if self.route.strategy == "explicit" else ""
        return fingerprint([self.catalog, asked])

    def info(self) -> RouteInfo:
        return RouteInfo(
            self.route.model, self.model, self.route.strategy, self.route.reason,
            self.route.cascade, tuple(self.tried), self.route.complexity,
        )  # fmt: skip

    def close(self) -> None:
        """The request is over: release the part of its token reservation that was not used."""
        self._gateway.close(self)

    def complete(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Completion:
        return self._gateway.complete(self, messages, system, max_tokens, temperature)

    def stream(
        self, messages: Sequence[Message], *, system: str, max_tokens: int, temperature: float = 0.0
    ) -> Iterator[str]:
        return self._gateway.stream(self, messages, system, max_tokens, temperature)


__all__ = ["AllModelsFailedError", "LLMProvider", "ModelGateway", "RoutedCall"]
