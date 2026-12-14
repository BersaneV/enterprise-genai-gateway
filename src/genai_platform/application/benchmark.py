"""RunBenchmark: the same questions through every catalog model, scored for quality, latency, tokens
and reference cost, so model choice (and the routing thresholds) rest on measurements.

Quality here is deliberately narrow and automatic: a question counts as correct when the answer is
grounded, cites the passage the golden case expects, and carries at least one [n] source marker.
It does not judge whether the prose is right (that is the evaluation slice's job)."""

from __future__ import annotations

import re
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from genai_platform.application.evaluation import GoldenCase
from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ports import Clock, LLMError, MetricsStore, ModelCatalog
from genai_platform.application.rag import AnswerQuestion, Caller
from genai_platform.domain.answers import Answer
from genai_platform.domain.identity import Principal
from genai_platform.domain.routing import complexity_score

MARKER = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
# Requests labelled by hand, to check that the complexity score separates lookups from reasoning.
SIMPLE = (
    "How often must passwords be rotated?",
    "Who approves a policy exception?",
    "How long are security audit logs retained?",
    "What is the SEV-1 notification window?",
    "Is multi-factor authentication required for the VPN?",
    "Where is the incident response runbook kept?",
)
COMPLEX = (
    "Compare the lockout rules of the password standard with NIST AC-7 and explain every gap.",
    "Analyze the trade-offs between retaining payroll records for seven years and minimizing "
    "personal data, then recommend a policy.",
    "Explain step by step how an incident is escalated, why each step exists, and what would "
    "change if the breach involved a processor.",
    "Summarize the differences between the retention schedule and the records policy, evaluate "
    "the risks of each and propose a remediation plan.",
    "Assess whether our incident-response runbook satisfies AC-7 and IR-6, justify the verdict "
    "and list the gaps in order of risk.",
    "Why does the audit log retention differ between policies, and what are the implications of "
    "aligning them?",
)


@dataclass(frozen=True)
class ModelResult:
    model: str
    tier: str
    questions: int
    correct: int  # grounded, cites the expected passage, has a [n] marker
    cited: int  # cites the expected passage
    refused: int  # out-of-corpus questions answered with "no evidence"
    out_of_corpus: int
    blocked: int  # questions the content policy stopped before any model ran (not scored)
    failed: int  # questions the gateway could not answer at all
    call_errors: (
        int  # model calls that failed, retried or not (a planner failure is not a question)
    )
    latencies: tuple[float, ...]  # seconds per in-corpus question
    input_tokens: int
    output_tokens: int
    cost_usd: float  # reference cost of everything measured, at the catalog's reference prices

    @property
    def asked(self) -> int:
        """Questions that reached a model: the scored ones and those outside the corpus."""
        return self.scored + self.out_of_corpus

    @property
    def scored(self) -> int:
        """In-corpus questions that reached the model."""
        return self.questions - self.blocked

    @property
    def quality(self) -> float:
        return self.correct / max(self.scored, 1)

    @property
    def p50(self) -> float:
        return statistics.median(self.latencies) if self.latencies else 0.0

    @property
    def p95(self) -> float:
        ordered = sorted(self.latencies)
        return ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))] if ordered else 0.0

    @property
    def cost_per_1k_questions(self) -> float:
        asked = self.asked
        return self.cost_usd / asked * 1000 if asked else 0.0


@dataclass(frozen=True)
class RoutingCheck:
    threshold: float
    simple_scores: tuple[float, ...]
    complex_scores: tuple[float, ...]

    @property
    def correct(self) -> int:
        return sum(s < self.threshold for s in self.simple_scores) + sum(
            s >= self.threshold for s in self.complex_scores
        )

    @property
    def total(self) -> int:
        return len(self.simple_scores) + len(self.complex_scores)


def check_routing(threshold: float) -> RoutingCheck:
    return RoutingCheck(
        threshold,
        tuple(complexity_score(q) for q in SIMPLE),
        tuple(complexity_score(q) for q in COMPLEX),
    )


class RunBenchmark:
    def __init__(  # noqa: PLR0913 - the use case, the gateway and what it measures with
        self,
        *,
        answers: AnswerQuestion,
        gateway: ModelGateway,
        metrics: MetricsStore,
        catalog: ModelCatalog,
        clock: Clock,
        principal: Principal,
    ) -> None:
        self._answers, self._gateway, self._metrics = answers, gateway, metrics
        self._catalog, self._clock, self._principal = catalog, clock, principal

    def execute(
        self,
        cases: Sequence[GoldenCase],
        out_of_corpus: Sequence[str],
        models: Sequence[str] | None = None,
        progress: Callable[[str], None] = lambda _: None,
    ) -> list[ModelResult]:
        catalog = self._catalog.current()
        return [
            self._run(catalog.models[name].tier, name, cases, out_of_corpus, progress)
            for name in (models or list(catalog.models))
        ]

    def _ask(self, model: str, question: str) -> tuple[float, Answer | None]:
        call = self._gateway.open(self._principal, question, model=model, fallback=False)
        caller = Caller(
            self._principal.subject, None, call
        )  # no document RBAC: the bench reads all
        started = self._clock.monotonic()
        try:
            answer = self._answers.execute(question, None, 256, caller)
        except LLMError:
            return self._clock.monotonic() - started, None
        finally:
            call.close()
        return self._clock.monotonic() - started, answer

    def _run(
        self, tier: str, model: str, cases: Sequence[GoldenCase], ooc: Sequence[str],
        progress: Callable[[str], None],
    ) -> ModelResult:  # fmt: skip
        correct = cited = failed = refused = blocked = 0
        latencies: list[float] = []
        for n, case in enumerate(cases, 1):
            seconds, answer = self._ask(model, case.query)
            progress(f"{model} {n}/{len(cases)} {seconds:.1f}s")
            latencies.append(seconds)
            if answer is None:
                failed += 1
                continue
            if answer.blocked:  # a policy refusal never reaches the model: nothing to score
                blocked += 1
                latencies.pop()
                continue
            hit = any(c.doc_id == case.uri and case.expected in c.text for c in answer.citations)
            cited += hit
            correct += bool(hit and answer.grounded and MARKER.search(answer.text))
        for question in ooc:
            _, answer = self._ask(model, question)
            if answer is None:
                failed += 1
            else:
                refused += not answer.grounded
        seen = self._metrics.snapshot().get(model)
        tokens = (seen.input_tokens, seen.output_tokens) if seen else (0, 0)
        errors = round(seen.samples * seen.error_rate) if seen else 0
        spec = self._catalog.current().models[model]
        return ModelResult(
            model, tier, len(cases), correct, cited, refused, len(ooc), blocked, failed, errors,
            tuple(latencies), tokens[0], tokens[1], spec.cost(*tokens),
        )  # fmt: skip
