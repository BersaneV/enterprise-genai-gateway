"""Slice 5a: the benchmark harness and the demo script, run against deterministic doubles (the real
models are `make bench` and `make demo-gateway`)."""

from __future__ import annotations

import json
import shutil
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from doubles_gateway import SECRET, FakeClock, FakeProvider, FakeProviders
from doubles_rag import OverlapReranker
from fastapi.testclient import TestClient

from genai_platform.application.benchmark import COMPLEX, SIMPLE, RunBenchmark, check_routing
from genai_platform.application.evaluation import GoldenCase
from genai_platform.application.gateway import ModelGateway
from genai_platform.application.ingestion import IngestDocument
from genai_platform.application.rag import AnswerQuestion
from genai_platform.domain.agents import AccessPolicy
from genai_platform.domain.chunking import hierarchical_chunks
from genai_platform.domain.documents import DocumentMetadata, SourceDocument
from genai_platform.domain.identity import Principal
from genai_platform.infrastructure.local.catalog import FileModelCatalog
from genai_platform.infrastructure.local.embedders import HashingEmbedder
from genai_platform.infrastructure.local.entities import RegexEntityExtractor
from genai_platform.infrastructure.local.identity import LocalJwtIdentity
from genai_platform.infrastructure.local.memory import (
    InMemoryAuditLog,
    InMemoryConversationStore,
    InMemoryVectorIndex,
)
from genai_platform.infrastructure.local.metrics import InMemoryMetrics
from genai_platform.infrastructure.local.parsers import LocalParser
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry
from genai_platform.infrastructure.local.quota import InMemoryQuotaStore
from genai_platform.presentation.api.app import create_app
from genai_platform.presentation.cli.gateway import (
    RECORDS_DOC,
    BenchSetup,
    bench_main,
    demo_main,
)
from genai_platform.presentation.cli.ingestion import load_golden

ROOT = Path(__file__).resolve().parents[1]
DOCS = [
    (
        "files/policies/password-standard.md",
        "identity",
        "Password standard: passwords are rotated every 90 days and never shared.",
    ),
    (
        RECORDS_DOC,
        "records-management",
        "record,retention\nsecurity audit logs,retained seven years and then destroyed\n"
        "payroll records,retained six years",
    ),
]
ACCESS = AccessPolicy(
    {
        "employee": frozenset({"identity"}),
        "compliance-analyst": frozenset({"identity", "records-management"}),
    }
)
MODELS = ("granite4:3b", "qwen3.5:4b", "gpt-oss:20b")


class Stack:
    def __init__(self, tmp_path: Path, providers: dict[str, FakeProvider]) -> None:
        self.catalog_path = tmp_path / "models.yaml"
        shutil.copy(ROOT / "policies" / "models.yaml", self.catalog_path)
        self.clock, self.audit, self.metrics = (
            FakeClock(),
            InMemoryAuditLog(),
            InMemoryMetrics(1000),
        )
        self.catalog = FileModelCatalog(self.catalog_path)
        self.gateway = ModelGateway(
            catalog=self.catalog, providers=FakeProviders(providers), quota=InMemoryQuotaStore(),
            metrics=self.metrics, clock=self.clock, audit=self.audit,
        )  # fmt: skip
        index, embedder = InMemoryVectorIndex(), HashingEmbedder()
        ingest = IngestDocument(
            parser=LocalParser(), extractor=RegexEntityExtractor(), embedder=embedder, index=index,
            chunker=partial(hierarchical_chunks, parent_size=2000, child_size=400), collection="b",
        )  # fmt: skip
        for uri, domain, text in DOCS:
            ingest.execute(SourceDocument(uri, text.encode(), DocumentMetadata("L", domain, "1")))
        self.answers = AnswerQuestion(
            llm=providers["qwen3.5:4b"], embedder=embedder, index=index, reranker=OverlapReranker(),
            prompts=YamlPromptRegistry(ROOT / "prompts"), conversations=InMemoryConversationStore(),
            collection="b", sleep=lambda _: None, audit=self.audit, access=ACCESS,
        )  # fmt: skip
        self.ingest = ingest


def providers(**modes: str) -> dict[str, FakeProvider]:
    names = (*MODELS, "ghost:1b")
    return {m: FakeProvider(m, mode=modes.get(m, "ok"), tokens=(100, 20)) for m in names}


def test_the_benchmark_scores_every_model_on_the_same_questions(tmp_path: Path) -> None:
    stack = Stack(tmp_path, providers())
    bench = RunBenchmark(answers=stack.answers, gateway=stack.gateway, metrics=stack.metrics,
                         catalog=stack.catalog, clock=stack.clock, principal=Principal("bench", frozenset({"compliance-analyst"})))  # fmt: skip
    golden = [
        GoldenCase(
            "How often are passwords rotated?",
            "files/policies/password-standard.md",
            "rotated every 90 days",
        )
    ]
    results = bench.execute(golden, ["Who painted the Mona Lisa?"])
    assert [r.model for r in results] == list(MODELS)
    for r in results:
        assert (r.questions, r.correct, r.cited, r.refused, r.out_of_corpus, r.failed) == (
            1,
            1,
            1,
            1,
            1,
            0,
        )
        assert r.quality == 1.0 and r.input_tokens > 0 and r.output_tokens > 0
        spec = stack.catalog.current().models[r.model]
        assert r.cost_usd == pytest.approx(spec.cost(r.input_tokens, r.output_tokens))
    cheap, dear = results[0], results[2]
    assert cheap.cost_usd < dear.cost_usd, "the reference prices make the large model cost more"


def test_a_model_that_is_down_is_a_failure_of_that_model_not_hidden_by_a_fallback(tmp_path: Path) -> None:  # fmt: skip
    stack = Stack(tmp_path, providers(**{"qwen3.5:4b": "down"}))
    bench = RunBenchmark(answers=stack.answers, gateway=stack.gateway, metrics=stack.metrics,
                         catalog=stack.catalog, clock=stack.clock, principal=Principal("bench", frozenset({"compliance-analyst"})))  # fmt: skip
    golden = [
        GoldenCase(
            "How often are passwords rotated?",
            "files/policies/password-standard.md",
            "rotated every 90 days",
        )
    ]
    by_model = {r.model: r for r in bench.execute(golden, ["Who painted the Mona Lisa?"])}
    down = by_model["qwen3.5:4b"]
    assert down.failed == 1 and down.correct == 0, "the in-corpus question needs the model"
    assert down.call_errors >= 2, "the planner failure of the other question is counted as an error"
    assert by_model["granite4:3b"].call_errors == 0
    assert by_model["granite4:3b"].failed == 0


def test_the_report_has_the_table_the_routing_check_and_is_written_as_md_and_json(tmp_path: Path) -> None:  # fmt: skip
    stack = Stack(tmp_path, providers())
    bench = RunBenchmark(answers=stack.answers, gateway=stack.gateway, metrics=stack.metrics,
                         catalog=stack.catalog, clock=stack.clock, principal=Principal("bench", frozenset({"compliance-analyst"})))  # fmt: skip
    golden = tmp_path / "golden.json"
    golden.write_text(
        json.dumps(
            [
                {
                    "query": "How often are passwords rotated?",
                    "uri": "files/policies/password-standard.md",
                    "expected": "rotated every 90 days",
                }
            ]
        )
    )
    out = tmp_path / "reports"
    code = bench_main([str(golden)], BenchSetup(bench, 0.5, load_golden, out))
    assert code == 0
    text = (out / "bench.md").read_text()
    assert "| Model | Tier | Quality |" in text and "`gpt-oss:20b`" in text and "1/1 (100%)" in text
    assert f"{check_routing(0.5).correct}/{len(SIMPLE) + len(COMPLEX)} labelled requests" in text
    data = json.loads((out / "bench.json").read_text())
    assert [m["model"] for m in data["models"]] == list(MODELS)
    assert data["routing"]["correct"] == data["routing"]["total"], (
        "the shipped threshold separates the labelled set"
    )


def test_the_complexity_score_separates_the_labelled_requests_at_the_shipped_threshold() -> None:
    catalog = yaml.safe_load((ROOT / "policies" / "models.yaml").read_text())
    check = check_routing(catalog["routing"]["complexity_threshold"])
    assert check.correct == check.total == 12


def test_the_demo_script_passes_against_deterministic_models(tmp_path: Path) -> None:
    stack = Stack(tmp_path, providers(**{"ghost:1b": "down"}))
    identity = LocalJwtIdentity(SECRET, audience="a", clock=stack.clock.now)
    users: dict[str, Any] = {"ana": ["employee"], "caio": ["compliance-analyst"], "visitor": []}
    app = create_app(answers=stack.answers, ingest=stack.ingest, audit=stack.audit, gateway=stack.gateway,
                     identity=identity, issuer=identity, dev_users=users)  # fmt: skip
    original = stack.catalog_path.read_text()
    out = tmp_path / "evidence"
    lines: list[str] = []
    code = demo_main(TestClient(app), stack.catalog_path, out, progress=lines.append)
    assert code == 0, "\n".join(lines)
    assert stack.catalog_path.read_text() == original, "the demo restores the catalog it edited"
    results = json.loads((out / "demo-results.json").read_text())
    assert results["passed"] == results["total"] == 11
    assert (out / "demo-transcript.md").read_text().count("| yes |") == 11
    second = json.loads((out / "demo-09-rate-limit-second.json").read_text())
    assert second["status"] == 429 and int(second["retry_after"]) > 0
