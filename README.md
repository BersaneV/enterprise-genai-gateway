# Enterprise GenAI Gateway & Agentic RAG

Review a policy against a compliance requirement, inspect the evidence and decide whether to open a ticket. A Python supervisor coordinates three specialists with Strands Agents. Two MCP servers connect the workflow to documents and enterprise tools.

[Watch the 90-second walkthrough](docs/review-demo.mp4) · [Reproduce the experiment](evals/reports/slice-04/README.md) · [Inspect the transcript](evals/reports/slice-04/demo-transcript.md)

![Supervisor, specialists and the human approval boundary](docs/review-flow.png)

### What happens before a ticket is created?

| Waiting for review | Approved | Declined |
|---|---|---|
| ![Pending](evals/reports/slice-04/e2e-1-approval-pending.png) | ![Approved](evals/reports/slice-04/e2e-2-approved.png) | ![Denied](evals/reports/slice-04/e2e-3-denied.png) |

These UI tests simulate the API. In a separate [local Ollama run](evals/reports/slice-04/demo-results.json), all three approvals created exactly one ticket each and all three denials left the count unchanged. The transcript also shows a missed source. A correct approval flow can still carry a flawed finding.

### Runtime and scope

The local stack uses Ollama and pgvector. The AWS configuration targets Bedrock and managed services. The coverage map tracks the AWS AIP-C01 objectives. Local tests do not establish production readiness on AWS.

> **Project status** — Slices 1 to 4 and slice 5a are in: document retrieval, multi-agent reviews, two MCP servers and the model
> gateway (auth, RBAC, quotas, routing, resilience). See the [coverage map](docs/coverage.md) for implementation and test evidence.
>
> **Model routing (slice 5a)** — The [router](src/genai_platform/application/routing.py) selects eligible models using latency, error rate or cost. Review the [metrics implementation](src/genai_platform/infrastructure/local/metrics.py) and [routing tests](tests/test_gateway_units.py).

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

The time limit of a **Graph** and of a **Swarm** is checked *between nodes*: a single slow node is not interrupted by it
(a Swarm also bounds each node by the same time); only the supervisor mode stops mid-call. The API refuses (422) a limit
the chosen mode does not enforce.

Run it with the real models (needs `make up`, `make models` and `make demo-ingest`):

```bash
make demo-agents ATTEMPTS=3   # approve and deny paths; transcript and success rates in evals/reports/slice-04/
```

Every call to a tool that crosses the trust boundary (the two MCP servers, the ensemble and the writer) passes the
guardrails, and every call, delegation between agents included, is audited and trailed (delegation is not screened
again: what crosses it was screened where it entered, see `docs/mcp-servers.md`); `tools/mutation_proof.py` switches each rule
off in turn and shows its tests going red (`evals/reports/slice-04/oracle-mutations.md`). Reviews and pending
approvals live in process memory (a restart loses a paused run); the audit log keeps the permanent record.

## Gateway (slice 5a): auth, RBAC, quotas, routing and resilience

Every model call of the answers API goes through one door, the **ModelGateway** (`application/gateway.py`). For each
request it identifies the caller (a JWT: local HS256 in `ENV=local`, a Cognito user pool on AWS), applies **RBAC by
document and by model** (403) and the **rate limit** and **token quota** per user (429, `Retry-After`), **routes** the
request (static, by content or by measured latency, error rate or cost) and calls the model with a deadline, retries
with exponential backoff and deterministic jitter, a **circuit breaker** per model and a **cascade** of fallbacks. The
answer says which model answered, why it was chosen and which models were tried (`model`, `route`).

| Piece | Where |
|---|---|
| Rules without IO: circuit breaker, backoff, quota windows, catalog parsing, complexity score | `domain/resilience.py`, `domain/quota.py`, `domain/models.py`, `domain/routing.py` |
| Gateway, routers, ports (`IdentityProvider`, `ModelCatalog`, `ProviderRegistry`, `QuotaStore`, `MetricsStore`, `Clock`) | `application/gateway.py`, `application/routing.py`, `application/ports.py` |
| Local adapters: catalog file with reload, HS256 JWT, in-memory quota and metrics, Ollama providers | `infrastructure/local/{catalog,identity,quota,metrics,providers,clock}.py` |
| AWS adapters: AppConfig catalog, Cognito JWKS, DynamoDB quota, Bedrock cross-Region inference profile | `infrastructure/aws/{appconfig,identity,quota,bedrock}.py` |
| Bearer middleware, 401/403/422/429 mapping, `model` and `route` in the response | `presentation/api/app.py`, `presentation/api/schemas.py` |
| The catalog (models, who may use them, routing, resilience, limits) and the development users | `policies/models.yaml`, `policies/identity.yaml` |

* **Catalog without restart.** `policies/models.yaml` is re-read when its content changes (an invalid file is ignored and the
  last valid catalog stays); on AWS the same document is an AppConfig profile.
* **RBAC reuses `policies/access.yaml`.** Roles map to document domains (a document added through the API has the domain
  `uploads`, which every listed role may read; retrieval drops passages the role may not read;
  naming such a document in `documents` is a 403) and, new in this slice, text-to-SQL tables map to domains too, so
  `query_compliance_db` and `/v1/sql-answers` refuse a table the role may not read. Models list the roles that may use them.
* **Local sign-in.** `POST /v1/auth/dev-token` issues a token for a user of `policies/identity.yaml`; the route exists only
  when `ENV` is exactly `local`. The signing key follows the rule of the other secrets: no `ENV=local`, no development key.
* **Measured, not guessed.** `make bench` compares quality, latency, tokens and reference cost per model with the real models
  (`evals/reports/slice-05a/bench.md`); `make demo-gateway` replays the routing, RBAC, fallback, catalog-edit and limit scenarios
  through the API (`evals/reports/slice-05a/demo-transcript.md`).

```bash
make bench            # needs make up, make models, make demo-ingest
make demo-gateway     # same; edits a copy of the catalog, never policies/models.yaml
```

Limits you should know: usage counters and metrics are in process memory locally (the DynamoDB quota store is the shared one);
a stream is billed by an estimate (4 characters per token) and can fall back only before its first chunk; a model call that
passes its deadline is abandoned, not killed; the complexity score is a heuristic (12 hand-labelled requests in the bench);
nothing here ran against AWS (Stubber, moto, a JWKS fixture and a faked Converse wire only).

## Cost and caching (slice 5b)

* **Tokens.** Every answer carries `usage`: the answer prompt estimated before the call and what the model calls
  reported (a stream is estimated at 4 characters per token), the same numbers the audit record and the quota hold.
  The prompt is pruned to stay under `MAX_PROMPT_TOKENS` (oldest turns first, then lower-ranked passages) and the answer
  is cut at its token limit (`truncated`).
* **Answer cache** (`ENV=local`, Postgres + pgvector): exact match on the question, then semantic match above
  `SEMANTIC_CACHE_THRESHOLD` (0.97) with the same identifiers, numbers (sign and order) and negations. Entries are shared only between
  requests with the same roles, requested documents, length, model, corpus version, catalog, prompts and policies; a
  follow-up in a conversation never reads or writes it. A hit says so (`cache`, "From cache" on screen) and costs no
  language model tokens.
* **Batch and concurrency.** `POST /v1/answer-batches` runs several questions in parallel, each admitted like a single
  request (one item per `conversation_id`); `MAX_CONCURRENT_ANSWERS` bounds the work in progress and refuses the excess
  with a 429.
* **Bedrock prompt caching.** `BEDROCK_PROMPT_CACHING=1` adds a cache point after the system prompt.

Evidence and limits: [`evals/reports/slice-05b/`](evals/reports/slice-05b/README.md).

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
