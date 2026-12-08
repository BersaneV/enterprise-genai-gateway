"""Answer eval CLI: run the golden questions through AnswerQuestion with the real model and report
citation accuracy, no-evidence behaviour and latency (the slice 2 proof of concept).

eval GOLDEN    write slice-02-answers.{md,json} under the reports directory
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from genai_platform.application.rag import AnswerQuestion
from genai_platform.presentation.cli.ingestion import load_golden

OUT_OF_CORPUS = [
    "Who won the 1998 football world cup final?",
    "Who painted the Mona Lisa?",
    "What is the boiling point of mercury on Venus?",
]


def _percentile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def main(
    argv: Sequence[str],
    answers: AnswerQuestion,
    reports_dir: Path = Path("evals/reports/slice-02"),
    today: date | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m genai_platform.composition.api")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("eval", help="answer the golden set and report").add_argument(
        "golden", type=Path
    )
    args = parser.parse_args(argv)
    rows: list[dict[str, object]] = []
    latencies: list[float] = []
    confidences: list[float] = []
    for case in load_golden(args.golden):
        started = time.perf_counter()
        answer = answers.execute(case.query)
        latencies.append(time.perf_counter() - started)
        confidences.append(answer.confidence)
        rank = next(
            (
                c.number
                for c in answer.citations
                if c.doc_id == case.uri and case.expected in c.text
            ),
            None,
        )
        rows.append({"query": case.query, "uri": case.uri, "grounded": answer.grounded,
                     "citation_rank": rank, "confidence": answer.confidence,
                     "seconds": round(latencies[-1], 2), "answer": answer.text})  # fmt: skip
    outside = []
    for question in OUT_OF_CORPUS:
        answer = answers.execute(question)
        outside.append({"query": question, "grounded": answer.grounded, "answer": answer.text})
    hits = sum(r["citation_rank"] is not None for r in rows)
    refused = sum(not o["grounded"] for o in outside)
    summary = {
        "date": (today or date.today()).isoformat(),
        "model": answers.model,
        "questions": len(rows),
        "citation_accuracy": round(hits / max(len(rows), 1), 3),
        "out_of_corpus_refused": f"{refused}/{len(outside)}",
        "latency_p50_s": round(statistics.median(latencies), 2),
        "latency_p95_s": round(_percentile(latencies, 0.95), 2),
        "mean_confidence": round(statistics.mean(confidences), 3),
    }
    lines = [
        "# Slice 2 answer evaluation (proof of concept)",
        "",
        f"Date: {summary['date']}. Model: `{summary['model']}`. Golden set: `{args.golden}`.",
        "A question passes when the expected passage of the expected document is among the",
        "answer's citations; questions outside the corpus must answer with no evidence.",
        "",
        "| Metric | Value |",
        "|---|---|",
        *(f"| {k} | {v} |" for k, v in summary.items() if k not in {"date", "model"}),
        "",
        "| # | Question | Cited at | Confidence | Seconds |",
        "|---|---|---|---|---|",
        *(
            f"| {i} | {r['query']} | {r['citation_rank'] or 'MISS'} | {r['confidence']}"
            f" | {r['seconds']} |"
            for i, r in enumerate(rows, 1)
        ),
        "",
        "## Outside the corpus",
        "",
        *(f"- {o['query']} -> grounded={o['grounded']}: {o['answer']}" for o in outside),
    ]
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "slice-02-answers.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    report = {"summary": summary, "questions": rows, "out_of_corpus": outside}
    (reports_dir / "slice-02-answers.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print("\n".join(lines))
    return 0 if hits == len(rows) and refused == len(outside) else 1
