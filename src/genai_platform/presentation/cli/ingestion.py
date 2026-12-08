"""Ingestion CLI: parse arguments, run the use cases the composition root injects, write reports.

ingest                 sync every store into every collection through the job queue; exits 1
                       when any document failed
eval GOLDEN [--k 5]    score the golden set per collection and compare candidate embedders
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from genai_platform.application.evaluation import (
    CompareEmbedders,
    EvaluateRetrieval,
    GoldenCase,
    choose_embedder,
)
from genai_platform.application.ingestion import IngestWorker, SyncCorpus
from genai_platform.application.ports import Embedder
from genai_platform.presentation.cli.reports import (
    embedders_json,
    embedders_markdown,
    ingestion_table,
    retrieval_json,
    retrieval_markdown,
)


@dataclass(frozen=True)
class IngestionCommands:
    syncs: Sequence[SyncCorpus]
    worker: IngestWorker
    evaluations: Mapping[str, EvaluateRetrieval]
    comparison: CompareEmbedders
    candidates: Mapping[str, Embedder]
    baselines: Mapping[str, Embedder]
    embedder_name: str


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m genai_platform.composition.ingestion")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ingest", help="sync the corpus into every collection")
    evaluate = sub.add_parser("eval", help="golden retrieval eval and embedder comparison")
    evaluate.add_argument("golden", type=Path)
    evaluate.add_argument("--k", type=int, default=5)
    return parser


def load_golden(path: Path) -> list[GoldenCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not all(
        isinstance(c, dict) and {"query", "uri", "expected"} <= c.keys() for c in raw
    ):
        raise ValueError(f"{path}: expected a list of {{query, uri, expected}} objects")
    return [GoldenCase(str(c["query"]), str(c["uri"]), str(c["expected"])) for c in raw]


def main(
    argv: Sequence[str],
    commands: IngestionCommands,
    reports_dir: Path = Path("evals/reports"),
    today: date | None = None,
) -> int:
    args = _parser().parse_args(argv)
    if args.command == "ingest":
        removed: dict[str, list[str]] = {}
        for sync in commands.syncs:
            removed.setdefault(sync.collection, []).extend(sync.execute().removed)
        reports = commands.worker.run()
        for collection, report in reports.items():
            report.removed = removed.get(collection, [])
        print(ingestion_table(reports))
        return 1 if any(r.failed for r in reports.values()) else 0
    cases, day = load_golden(args.golden), today or date.today()
    retrieval = {c: e.execute(cases, args.k) for c, e in commands.evaluations.items()}
    trials = commands.comparison.execute(
        commands.candidates, cases, args.k, baselines=commands.baselines
    )
    chosen = choose_embedder(trials)
    outputs = {
        "slice-01-retrieval.md": retrieval_markdown(retrieval, commands.embedder_name, day),
        "slice-01-retrieval.json": retrieval_json(retrieval, commands.embedder_name, day) + "\n",
        "slice-01-embedders.md": embedders_markdown(trials, chosen, day),
        "slice-01-embedders.json": embedders_json(trials, chosen, day) + "\n",
    }
    for name, content in outputs.items():
        (reports_dir / name).write_text(content, encoding="utf-8")
    print(outputs["slice-01-retrieval.md"] + "\n" + outputs["slice-01-embedders.md"])
    return 0 if all(r.hit_rate == 1 for r in retrieval.values()) else 1
