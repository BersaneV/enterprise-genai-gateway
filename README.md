# Enterprise GenAI Gateway & Agentic RAG

A multi-agent enterprise assistant for technical and compliance documents, built to demonstrate, skill by skill,
everything the **AWS Certified Generative AI Developer – Professional (AIP-C01)** exam covers, at zero cost.

**Dual mode.** The same code runs on a free local stack (`ENV=local`: Ollama, pgvector, Presidio, Phoenix) or on
Amazon Bedrock and managed AWS services (`ENV=aws`). The AWS side is infrastructure as code, synthesized and
security-checked in CI, never left running.

> Status: **slice 1 of 10**, ingestion and vector index. Features land slice by slice; [`docs/coverage.md`](docs/coverage.md)
> shows which of the guide's 98 skills are done and where the evidence is.

## Quick start

Requires Docker, [uv](https://docs.astral.sh/uv/) and Node.js 22 (for the CDK CLI).

```bash
make install   # Python 3.12 deps for app and infra
make up        # Postgres + pgvector, Phoenix (http://localhost:6006)
make check     # lint, mypy --strict, architecture contract, tests, coverage map, cdk synth + cdk-nag + checkov
```

Local models (needs [Ollama](https://ollama.com) and about 22 GB of disk):

```bash
make doctor         # compose, Colima disk, Ollama and the pinned model digests (tools/ollama-models.lock)
make models         # pull qwen3.5:4b, gpt-oss:20b, qwen3-embedding:0.6b, qwen3-vl:4b, mxbai-embed-large
make install-local  # adds Docling (PDF tables, DOCX, audio ASR; pulls torch)
make demo-ingest    # ingest data/corpus (MD, HTML, CSV, PDF, PNG, MP3) into three indexes, print quality metrics
make eval-local     # 15 golden queries per index + embedder comparison -> evals/reports/
```

## Ingestion (slice 1)

`IngestDocument` validates, extracts, enriches, chunks, embeds and upserts by content hash: re-ingesting an unchanged
document embeds nothing, an edited one re-embeds only the changed passages, and a document gone from its source is
dropped from the index. Each port has a local and an AWS adapter that pass the same contract tests:

| Port | `ENV=local` | `ENV=aws` |
|---|---|---|
| DocumentStore | folder with `.meta.json` sidecars, Markdown wiki connector | S3 (user metadata) |
| Parser | stdlib (MD, HTML, CSV), Docling (PDF, DOCX, audio), qwen3-vl (images) | Textract AnalyzeDocument |
| EntityExtractor | regex rules (control IDs, emails, phones, dates) | Comprehend DetectEntities |
| Embedder | Ollama qwen3-embedding:0.6b (1024 dims) | Titan Text Embeddings V2 (1024 dims) |
| VectorIndex | pgvector HNSW + tsvector, Alembic migrations | S3 Vectors |
| JobQueue | Postgres `FOR UPDATE SKIP LOCKED` | SQS |

The corpus in `data/corpus/` is NIST SP 800-53 Rev. 5 (public domain) plus internal policies of a fictitious company
with invented PII; provenance in [`data/corpus/SOURCES.md`](data/corpus/SOURCES.md).

## Architecture

Clean architecture; dependencies point inward and CI fails on any violation (`make arch`).

```mermaid
flowchart TB
  composition["composition<br/>(wires adapters by ENV)"]
  presentation["presentation<br/>(API, workers, MCP servers)"]
  infrastructure["infrastructure<br/>(local/ and aws/ adapters)"]
  application["application<br/>(use cases + ports)"]
  domain["domain<br/>(entities, rules)"]
  composition --> presentation & infrastructure
  presentation --> application
  infrastructure --> application
  application --> domain
```

| Path | Purpose |
|---|---|
| `src/genai_platform/` | Application code, one package per layer |
| `infra/` | AWS CDK stacks (Python), cdk-nag on every synth |
| `tools/coverage_check.py` | Validates the coverage map against the exam guide |
| `db/migrations/` | Alembic migrations (plain SQL) |
| `data/corpus/`, `evals/` | Sample corpus, golden queries and versioned eval reports |
| `docs/coverage.md` | The 98 AIP-C01 skills → slice → evidence |

## License

[MIT](LICENSE)
