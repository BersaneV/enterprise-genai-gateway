# Enterprise GenAI Gateway & Agentic RAG

Review a policy against a compliance requirement, inspect the evidence and decide whether to open a ticket. A Python supervisor coordinates research, assessment and drafting with Strands Agents. Two MCP servers connect the workflow to documents and enterprise tools.

[![The approval screen shows the proposed ticket, a completed review after approval, and a denial with no ticket.](evals/reports/slice-04/approval-preview.gif)](evals/reports/slice-04/approval-preview.mp4)

[Replay the 12-second preview](evals/reports/slice-04/approval-preview.mp4) · [Watch the 90-second walkthrough](docs/review-demo.mp4) · [Read the demo and run it locally](evals/reports/slice-04/README.md)

The preview uses Playwright captures with a simulated API. In a separate local Ollama run, all three approvals created one ticket each in the mock legacy system and all three denials left the count unchanged. The recorded run also shows that the agent missed the relevant password standard. [Run data](evals/reports/slice-04/demo-results.json) · [Transcript and tool trail](evals/reports/slice-04/demo-transcript.md)

### Runtime and scope

The local stack uses Ollama and pgvector. The AWS configuration targets Bedrock and managed services. The coverage map tracks the AWS AIP-C01 objectives. Local tests do not establish production readiness on AWS.

> **Project status** — This branch covers slices 1–4, including document retrieval, multi-agent reviews and two MCP servers. See the [coverage map](docs/coverage.md) for implementation and test evidence.
>
> **Model routing (slice 5a)** — Available on the [development branch](https://github.com/BersaneV/enterprise-genai-gateway/tree/feat/slice-05a-routing-resilience). The [router](https://github.com/BersaneV/enterprise-genai-gateway/blob/23cedc73d474762e8f644d0c4ebea92baa4d4ff5/src/genai_platform/application/routing.py) selects eligible models using latency, error rate or cost. Review the [metrics implementation](https://github.com/BersaneV/enterprise-genai-gateway/blob/23cedc73d474762e8f644d0c4ebea92baa4d4ff5/src/genai_platform/infrastructure/local/metrics.py) and [routing tests](https://github.com/BersaneV/enterprise-genai-gateway/blob/23cedc73d474762e8f644d0c4ebea92baa4d4ff5/tests/test_gateway_units.py).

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
make models         # pull qwen3.5:4b, gpt-oss:20b, qwen3-embedding:0.6b, qwen3-vl:4b, mxbai-embed-large, granite4:3b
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

## Agents and MCP (slice 4)

![The supervisor delegates to a researcher, analyst and writer, then stops for human approval before creating a ticket.](docs/review-flow.png)

A **compliance review**: a supervisor agent delegates to a researcher, a compliance analyst and a writer
(agents-as-tools on [Strands Agents](https://github.com/strands-agents), the same specialists also run as a
Graph with a conditional edge or as a Swarm). The researcher searches the corpus and the compliance database
through two MCP servers, the analyst classifies the finding by a **vote of several models**, the writer drafts
it with a prompt chain that branches on the verdict, and the supervisor may propose a ticket in the legacy
system. **Nothing is created until a person approves**: the run pauses on a Strands interrupt, the approval
screen lists what is about to happen, and `create_ticket` itself refuses to run without a token bound to the
exact approved arguments. A "no" ends the run with no effect.

| Piece | Where |
|---|---|
| `AgentRuntime` port and the review use cases | `application/ports.py`, `application/reviews.py`, `application/agents.py` |
| Strands runtime (Ollama locally, Bedrock on AWS, sessions in files or S3) | `infrastructure/strands_runtime.py`, `infrastructure/{local,aws}/agents.py` |
| MCP servers (mcp 2.3, stateless streamable HTTP) | `presentation/mcp/` (`docs-search` for Lambda, `enterprise-tools` for ECS) |
| Legacy ticket mock (slow, flaky, signed webhooks) and its client | `tools/legacy_mock/`, `infrastructure/legacy.py` |
| Limits with stop reasons (turns, tokens, time, nodes, handoffs) and cancellation | `domain/agents.py`, `infrastructure/strands_runtime.py` |

Run it with the real models (needs `make up`, `make models` and `make demo-ingest`):

```bash
make demo-agents ATTEMPTS=3   # approve and deny paths; transcript and success rates in evals/reports/slice-04/
```

Every call to a tool that crosses the trust boundary (the two MCP servers, the ensemble and the writer) passes the
guardrails, and every call, delegation between agents included, is audited and trailed (delegation is not screened
again: what crosses it was screened where it entered, see `docs/mcp-servers.md`); `tools/mutation_proof.py` switches each rule
off in turn and shows its tests going red (`evals/reports/slice-04/oracle-mutations.md`). Reviews and pending
approvals live in process memory (a restart loses a paused run); the audit log keeps the permanent record.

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
