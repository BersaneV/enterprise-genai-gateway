"""Render ingestion and retrieval-evaluation results as text tables and Markdown."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from datetime import date

from genai_platform.application.evaluation import RetrievalReport
from genai_platform.application.ingestion import SyncReport

HEADER = (
    f"{'document':58} {'type':24} {'chars':>7} {'chunks':>6} {'embed':>5} {'del':>4} {'ents':>4}"
    "  quality"
)


def ingestion_table(reports: Mapping[str, SyncReport]) -> str:
    """One block per collection: per-document counts and data-quality metrics, then totals."""
    out: list[str] = []
    for collection, report in reports.items():
        out.append(f"\n== {collection}")
        out.append(HEADER)
        for r in sorted(report.ingested, key=lambda r: r.doc_id):
            q = r.quality
            notes = (
                ", ".join(q.warnings)
                or f"dup_lines={q.duplicate_line_ratio:.2f} bad_chars={q.replacement_ratio:.3f}"
            )
            out.append(
                f"{r.doc_id[:58]:58} {r.media_type[:24]:24} {q.chars:>7} {r.chunks:>6} "
                f"{r.embedded:>5} {r.deleted:>4} {r.entities:>4}  {notes}"
            )
        for uri, error in sorted(report.failed.items()):
            out.append(f"{uri[:58]:58} FAILED: {error}")
        done = report.ingested
        kinds = dict(sorted(Counter(r.media_type for r in done).items()))
        complete = sum(r.quality.metadata_complete for r in done)
        out.append(
            f"documents={len(done)} failed={len(report.failed)} removed={len(report.removed)} "
            f"chunks={sum(r.chunks for r in done)} embedded={sum(r.embedded for r in done)} "
            f"metadata_complete={complete}/{len(done)} formats={kinds}"
        )
    return "\n".join(out)


def retrieval_markdown(reports: Mapping[str, RetrievalReport], embedder: str, today: date) -> str:
    lines = [
        "# Slice 1 retrieval evaluation",
        "",
        f"Date: {today.isoformat()}. Embedder: `{embedder}`.",
        "Golden set: `evals/golden/slice-01.json` (15 queries).",
        "A case hits when the expected passage of the expected document is in the top k.",
        "",
        "| Collection (chunking) | k | Hit rate | MRR |",
        "|---|---|---|---|",
        *(f"| {c} | {r.k} | {r.hit_rate:.2f} | {r.mrr:.2f} |" for c, r in reports.items()),
        "",
        "## Misses",
        "",
    ]
    misses = [
        f"- `{c}`: {res.case.query} (expected `{res.case.uri}`)"
        for c, r in reports.items()
        for res in r.results
        if res.rank is None
    ]
    return "\n".join([*lines, *(misses or ["None."]), ""])


def retrieval_json(reports: Mapping[str, RetrievalReport], embedder: str, today: date) -> str:
    return json.dumps(
        {
            "date": today.isoformat(),
            "embedder": embedder,
            "collections": {
                c: {
                    "k": r.k,
                    "hit_rate": r.hit_rate,
                    "mrr": r.mrr,
                    "ranks": {res.case.query: res.rank for res in r.results},
                }
                for c, r in reports.items()
            },
        },
        indent=2,
    )
