"""Recompute workflow metrics from the recorded, local demonstrations."""

import json
import math
import statistics
from pathlib import Path

runs = json.loads(Path(__file__).with_name("demo-results.json").read_text())["results"]
for path in ("approve", "deny"):
    rows = [row for row in runs if row["path"] == path]
    times = sorted(row["seconds"] for row in rows)
    passed = sum(
        row["ok"] and row["tickets_after"] - row["tickets_before"] == int(path == "approve")
        for row in rows
    )
    print(
        path,
        passed,
        "/",
        len(rows),
        "mean",
        round(statistics.mean(times), 1),
        "p50",
        statistics.median(times),
        "p95",
        times[math.ceil(0.95 * len(times)) - 1],
    )
