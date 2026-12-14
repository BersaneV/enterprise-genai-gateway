"""Gateway CLI: the model benchmark (`make bench`) and the live demo (`make demo-gateway`).

bench GOLDEN [--models a,b]   every catalog model over the golden questions: quality, latency,
                              tokens, reference cost; writes bench.{md,json} under the reports dir
demo                          routing, RBAC, fallback, catalog reload and limits, over HTTP
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from genai_platform.application.benchmark import (
    COMPLEX,
    SIMPLE,
    ModelResult,
    RoutingCheck,
    RunBenchmark,
    check_routing,
)
from genai_platform.application.evaluation import GoldenCase

OUT_OF_CORPUS = [
    "Who won the 1998 football world cup final?",
    "Who painted the Mona Lisa?",
    "What is the boiling point of mercury on Venus?",
]
REPORTS = Path("evals/reports/slice-05a")
HTTP_OK, HTTP_FORBIDDEN, HTTP_LIMITED = 200, 403, 429


def bench_markdown(
    results: Sequence[ModelResult], routing: RoutingCheck, note: str, today: str
) -> str:
    lines = [
        "# Model benchmark: quality x cost x latency",
        "",
        f"Date: {today}. {note}",
        "",
        "Each model answered the same questions through the gateway (retrieval and prompts are",
        "identical, only the model changes). **Quality** is the share of in-corpus questions whose",
        "answer is grounded, cites the passage the golden case expects and carries a `[n]` source",
        "marker (questions the content policy blocks before any model runs are not scored); it",
        "does not judge the prose. **Cost** applies the *illustrative* reference prices of",
        "`policies/models.yaml` to the tokens the models reported (local models are not billed).",
        "Tokens and cost are per question that reached a model: the scored in-corpus questions",
        "plus the ones outside the corpus (blocked questions never reach one).",
        "Latency is the whole RAG answer (plan call + answer call) on this machine; the first",
        "question of each model also pays for loading it into memory.",
        "",
        "| Model | Tier | Quality | Cited | Refused out-of-corpus | p50 s | p95 s |"
        " Tokens in / out per question | Ref. cost per 1k questions (USD) | Blocked by policy |"
        " Failed | Call errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        asked = max(r.asked, 1)
        lines.append(
            f"| `{r.model}` | {r.tier} | {r.correct}/{r.scored} ({r.quality:.0%}) |"
            f" {r.cited}/{r.scored} | {r.refused}/{r.out_of_corpus} |"
            f" {r.p50:.1f} | {r.p95:.1f} |"
            f" {r.input_tokens / asked:.0f} / {r.output_tokens / asked:.0f} |"
            f" {r.cost_per_1k_questions:.3f} | {r.blocked} | {r.failed} | {r.call_errors} |"
        )
    lines += [
        "",
        "## The complexity score on hand-labelled requests",
        "",
        f"Threshold {routing.threshold:.2f}: {routing.correct}/{routing.total} labelled requests",
        "fall on the side of their label (below = simple, at or above = complex).",
        "",
        "| Label | Score | Request |",
        "|---|---|---|",
        *(
            f"| simple | {s:.2f} | {q} |"
            for s, q in zip(routing.simple_scores, SIMPLE, strict=True)
        ),
        *(
            f"| complex | {s:.2f} | {q} |"
            for s, q in zip(routing.complex_scores, COMPLEX, strict=True)
        ),
    ]
    return "\n".join(lines) + "\n"


def bench_json(results: Sequence[ModelResult], routing: RoutingCheck, today: str) -> dict[str, Any]:
    return {
        "date": today,
        "models": [
            {
                "model": r.model,
                "tier": r.tier,
                "questions": r.questions,
                "correct": r.correct,
                "quality": round(r.quality, 3),
                "cited": r.cited,
                "refused": r.refused,
                "out_of_corpus": r.out_of_corpus,
                "blocked": r.blocked,
                "failed": r.failed,
                "call_errors": r.call_errors,
                "p50_s": round(r.p50, 2),
                "p95_s": round(r.p95, 2),
                "latencies_s": [round(x, 2) for x in r.latencies],
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "reference_cost_usd": round(r.cost_usd, 6),
                "reference_cost_per_1k_questions_usd": round(r.cost_per_1k_questions, 4),
            }
            for r in results
        ],
        "routing": {
            "threshold": routing.threshold,
            "correct": routing.correct,
            "total": routing.total,
            "simple": list(routing.simple_scores),
            "complex": list(routing.complex_scores),
        },
    }


@dataclass(frozen=True)
class BenchSetup:
    benchmark: RunBenchmark
    threshold: float
    load_golden: Callable[[Path], list[GoldenCase]]
    reports_dir: Path = REPORTS
    today: date | None = None


def bench_main(argv: Sequence[str], setup: BenchSetup) -> int:
    parser = argparse.ArgumentParser(prog="python -m genai_platform.composition.gateway bench")
    parser.add_argument("golden", type=Path)
    parser.add_argument(
        "--models", default="", help="comma-separated catalog models (default: all)"
    )
    parser.add_argument("--limit", type=int, default=0, help="only the first N golden questions")
    args = parser.parse_args(argv)
    cases = setup.load_golden(args.golden)
    cases = cases[: args.limit] if args.limit else cases
    models = [m for m in args.models.split(",") if m] or None
    results = setup.benchmark.execute(
        cases, OUT_OF_CORPUS, models, progress=lambda m: print(m, flush=True)
    )
    routing = check_routing(setup.threshold)
    day = (setup.today or date.today()).isoformat()
    note = (
        f"{len(cases)} golden questions (`{args.golden}`; those the content policy blocks are"
        f" not scored) and {len(OUT_OF_CORPUS)} outside the corpus."
    )
    setup.reports_dir.mkdir(parents=True, exist_ok=True)
    markdown = bench_markdown(results, routing, note, day)
    (setup.reports_dir / "bench.md").write_text(markdown, encoding="utf-8")
    report = json.dumps(bench_json(results, routing, day), indent=2) + "\n"
    (setup.reports_dir / "bench.json").write_text(report, encoding="utf-8")
    print(markdown)
    return 1 if any(r.failed for r in results) else 0


# --- the live demo ---

SIMPLE_QUESTION = "How long are security audit logs retained?"
COMPLEX_QUESTION = (
    "Compare the incident response runbook with the data retention schedule, explain where they "
    "disagree about how long evidence is kept and recommend how to reconcile them step by step."
)
RECORDS_DOC = "files/policies/data-retention-schedule.csv"


@dataclass(frozen=True)
class Scenario:
    name: str
    claim: str
    user: str
    question: str
    expect: Callable[[Any, dict[str, Any]], bool]  # (response, body) -> as the claim says?
    extra: dict[str, Any] = field(default_factory=dict)  # model=, documents=
    catalog: Callable[[dict[str, Any]], None] | None = None  # edit the catalog file first


def _answered_by(model: str, strategy: str | None = None) -> Callable[[Any, dict[str, Any]], bool]:
    def check(response: Any, body: dict[str, Any]) -> bool:
        return (
            response.status_code == HTTP_OK
            and body["model"] == model
            and (strategy is None or body["route"]["strategy"] == strategy)
        )

    return check


def _status(code: int, word: str = "") -> Callable[[Any, dict[str, Any]], bool]:
    return lambda response, body: (
        response.status_code == code and word in str(body.get("detail", ""))
    )


def _employee_gets_small(small: str) -> Callable[[Any, dict[str, Any]], bool]:
    return lambda response, body: (
        _answered_by(small)(response, body) and "not permitted" in body["route"]["reason"]
    )


def _fell_back(first: str, then: str) -> Callable[[Any, dict[str, Any]], bool]:
    return lambda response, body: (
        _answered_by(then)(response, body)
        and body["route"]["selected"] == first
        and body["route"]["fallbacks"] == [then]
    )


def _static_granite(catalog: dict[str, Any]) -> None:
    catalog["routing"].update({"strategy": "static", "default": "granite4:3b"})


def _ghost_first(catalog: dict[str, Any]) -> None:
    catalog["models"]["ghost:1b"] = {"tier": "small", "cost": {}, "roles": ["*"]}
    catalog["routing"].update(
        {"strategy": "static", "default": "ghost:1b",
         "cascade": ["ghost:1b", "qwen3.5:4b", "granite4:3b"]}
    )  # fmt: skip
    catalog["resilience"]["attempts_per_model"] = 1


def _one_request_an_hour(catalog: dict[str, Any]) -> None:
    catalog["limits"] = {"requests": {"amount": 1, "window_seconds": 3600}}


def _hundred_tokens_an_hour(catalog: dict[str, Any]) -> None:
    catalog["limits"] = {"tokens": {"amount": 100, "window_seconds": 3600}}


def scenarios(small: str, large: str) -> list[Scenario]:
    return [
        Scenario(
            "01-simple-analyst",
            "a simple question goes to the small model",
            "caio",
            SIMPLE_QUESTION,
            _answered_by(small, "content"),
        ),
        Scenario(
            "02-complex-analyst",
            "a complex question goes to the large model",
            "caio",
            COMPLEX_QUESTION,
            _answered_by(large, "content"),
        ),
        Scenario(
            "03-complex-employee",
            "the large model is not for employees: the small one answers and says why",
            "ana",
            COMPLEX_QUESTION,
            _employee_gets_small(small),
        ),
        Scenario(
            "04-model-forbidden",
            "naming a model the role may not use is a 403",
            "ana",
            SIMPLE_QUESTION,
            _status(HTTP_FORBIDDEN, large),
            {"model": large},
        ),
        Scenario(
            "05-document-forbidden",
            "naming a document the role may not read is a 403",
            "ana",
            SIMPLE_QUESTION,
            _status(HTTP_FORBIDDEN, RECORDS_DOC),
            {"documents": [RECORDS_DOC]},
        ),
        Scenario(
            "06-catalog-edited",
            "the catalog file was edited: the next request uses it, no restart",
            "caio",
            SIMPLE_QUESTION,
            _answered_by("granite4:3b", "static"),
            catalog=_static_granite,
        ),
        Scenario(
            "07-fallback",
            "the selected model is not there: the gateway falls back and says so",
            "caio",
            SIMPLE_QUESTION,
            _fell_back("ghost:1b", small),
            catalog=_ghost_first,
        ),
        Scenario(
            "08-rate-limit-first",
            "the first request of the window passes",
            "caio",
            SIMPLE_QUESTION,
            _answered_by(small),
            catalog=_one_request_an_hour,
        ),
        Scenario(
            "09-rate-limit-second",
            "the second one is a 429 with Retry-After",
            "caio",
            SIMPLE_QUESTION,
            _status(HTTP_LIMITED, "rate limit"),
        ),
        Scenario(
            "10-quota-first",
            "the token quota is checked before a call and billed after it",
            "visitor",
            SIMPLE_QUESTION,
            _answered_by(small),
            catalog=_hundred_tokens_an_hour,
        ),
        Scenario(
            "11-quota-second",
            "a spent token quota is a 429",
            "visitor",
            SIMPLE_QUESTION,
            _status(HTTP_LIMITED, "quota"),
        ),
    ]


def _retry_after(response: Any) -> dict[str, str]:
    header = response.headers.get("retry-after")
    return {"retry_after": header} if header else {}


def _digest(response: Any) -> dict[str, Any]:
    body = response.json()
    if response.status_code != HTTP_OK:
        return dict(body)
    keep = {k: body[k] for k in ("model", "route", "grounded", "confidence_label")}
    return {**keep, "answer": body["answer"][:300]}


def demo_main(
    client: Any,
    catalog_file: Path,
    reports_dir: Path = REPORTS,
    today: date | None = None,
    progress: Callable[[str], None] = print,
) -> int:
    """Real stack, real models: the scenarios of the slice over HTTP. `catalog_file` is the file the
    running API reloads; the demo edits it between requests and restores it at the end."""
    original = catalog_file.read_text(encoding="utf-8")
    base = yaml.safe_load(original)
    reports_dir.mkdir(parents=True, exist_ok=True)
    tokens: dict[str, str] = {}
    results: list[dict[str, Any]] = []
    try:
        for step in scenarios(base["routing"]["small"], base["routing"]["large"]):
            if step.catalog:
                data = yaml.safe_load(original)
                step.catalog(data)
                catalog_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
            if step.user not in tokens:
                login = client.post("/v1/auth/dev-token", json={"username": step.user})
                tokens[step.user] = login.json()["access_token"]
            progress(f"{step.name}: {step.user} asks ({step.claim})")
            response = client.post(
                "/v1/answers",
                json={"question": step.question, **step.extra},
                headers={"Authorization": f"Bearer {tokens[step.user]}"},
            )
            row: dict[str, Any] = {
                "scenario": step.name, "claim": step.claim, "user": step.user,
                "request": {"question": step.question, **step.extra},
                "status": response.status_code, "ok": bool(step.expect(response, response.json())),
                **_retry_after(response),
                "response": _digest(response),
            }  # fmt: skip
            results.append(row)
            (reports_dir / f"demo-{step.name}.json").write_text(
                json.dumps(row, indent=2) + "\n", encoding="utf-8"
            )
            shown = row["response"].get("model") or row["response"].get("detail", "")
            progress(f"  -> {response.status_code} {shown} {'ok' if row['ok'] else 'UNEXPECTED'}")
    finally:
        catalog_file.write_text(original, encoding="utf-8")
    passed = sum(r["ok"] for r in results)
    day = (today or date.today()).isoformat()
    summary = {"date": day, "passed": passed, "total": len(results), "scenarios": results}
    (reports_dir / "demo-results.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    lines = [
        "# Gateway demo: real stack, real models",
        "",
        f"Date: {day}. Each row is a request to the running API (`POST /v1/answers`) made as a",
        "development user.",
        "",
        "| Scenario | What it shows | User | Status | Model | Route or refusal | As expected |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        resp = r["response"]
        route = resp.get("route") or {}
        why = route.get("reason") or resp.get("detail", "")
        if route.get("fallbacks"):
            why += f" (fell back from {route['selected']}, tried {', '.join(route['fallbacks'])})"
        lines.append(
            f"| {r['scenario']} | {r['claim']} | {r['user']} | {r['status']} |"
            f" {resp.get('model', '')}"
            f" | {why} | {'yes' if r['ok'] else '**NO**'} |"
        )
    (reports_dir / "demo-transcript.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    progress(f"{passed}/{len(results)} scenarios as expected")
    return 0 if passed == len(results) else 1
