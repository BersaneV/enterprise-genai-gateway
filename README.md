# Enterprise GenAI Gateway

[Português](README.pt-BR.md) · [Try the approval simulation](https://bersanev.github.io/playground/?lang=en#approval) · [Case study and video](https://bersanev.github.io/projects/enterprise-genai-gateway/?lang=en)

Review a policy against a compliance requirement, check the evidence and decide whether to open a ticket. A Python supervisor coordinates research, analysis and drafting through Strands Agents. Two MCP servers provide document search and access to enterprise tools.

![How research, assessment and writing lead to a human decision](docs/review-flow.png)

## Try a review

**In the browser** — The [playground](https://bersanev.github.io/playground/?lang=en#approval) simulates approval and denial. It never calls an external ticket system.

**Without model downloads** — Inspect the [recorded request and tool calls](evals/reports/slice-04/demo-transcript.md). To replay the recorded outcomes with just Python 3, run this from the repository root.

```sh
python3 - <<'PY'
import json
from pathlib import Path
runs = json.loads(Path("evals/reports/slice-04/demo-results.json").read_text())["results"]
for run in runs:
    change = run["tickets_after"] - run["tickets_before"]
    print(run["path"], run["status"], "tickets added", change)
PY
```

**With local models** — Install Docker with Compose, Python 3.12, uv, Node.js 22 and Ollama. Allow about 22 GB for model files plus space for the stack. The [development guide](DEVELOPMENT.md) includes setup details and alternative entry points.

```sh
make install
make up
make models
make doctor
make install-local
make demo-ingest
make demo-agents ATTEMPTS=3
```

Use a disposable local environment. The demo writes to a mock ticket service and refreshes tracked reports. Use `make down` to stop the stack.

## What works on main

| Capability | Evidence |
|---|---|
| Document ingestion and retrieval | [Embedding comparison](evals/reports/slice-01-embedders.md) |
| Multi-agent review and human approval | [Workflow results](evals/reports/slice-04/README.md) |
| Tool discovery and execution | [MCP servers](docs/mcp-servers.md) · [Protocol tests](tests/oracle/test_mcp_protocol.py) |
| Role-aware routing, rate limits and fallback | [Router](src/genai_platform/application/routing.py) · [Gateway trial](evals/reports/slice-05a/demo-transcript.md) |
| Metrics and error handling | [Model metrics](src/genai_platform/infrastructure/local/metrics.py) · [Tests](tests/oracle/test_gateway_resilience.py) |

See the [roadmap](ROADMAP.md) for work on separate branches, including semantic caching.

## How the review behaves

| Pending | Approved | Declined |
|---|---|---|
| ![Waiting for review](evals/reports/slice-04/e2e-1-approval-pending.png) | ![Approved](evals/reports/slice-04/e2e-2-approved.png) | ![Declined](evals/reports/slice-04/e2e-3-denied.png) |

The screenshots use a simulated API. In a separate local Ollama experiment, all three approvals created one ticket each. All three denials left the count unchanged. The researcher missed the intended policy in a recorded run. An approval test can pass even when the evidence behind the finding is incomplete.

## Choosing a model

The [benchmark](evals/reports/slice-05a/bench.md) scores whether the answer is grounded and cites the expected passage. Nineteen in-scope questions were scored. One was blocked before generation. Each model declined the three out-of-scope questions.

| Model | Passed | p50 / p95 | Tokens in / out per question | Illustrative USD / 1,000 questions |
|---|---:|---:|---:|---:|
| Granite 4 3B | 17/19 | 2.5 / 4.2 s | 604 / 69 | 0.044 |
| Qwen 3.5 4B | 18/19 | 4.3 / 5.6 s | 641 / 122 | 0.113 |
| GPT-OSS 20B | 16/19 | 7.2 / 11.5 s | 715 / 183 | 1.048 |

The runs used local hardware. Prices are examples from the model catalog, not a cloud bill. These scores do not grade writing quality.

## Operational limits

Local review state lives in memory. Restarting the process loses paused reviews. The [model card](docs/model-card.md) and [development guide](DEVELOPMENT.md) describe further limits.

Usage counters and metrics are in process memory locally (the DynamoDB quota store is the shared one).
A stream is billed by an estimate (4 characters per token) and can fall back only before its first chunk. A model call that
passes its deadline is abandoned, not killed; the complexity score is a heuristic (12 hand-labelled requests in the bench);
nothing here ran against AWS (Stubber, moto, a JWKS fixture and a faked Converse wire only).

## Architecture

The application defines ports for storage, models and tools. The composition layer selects the adapters. [Engineering decisions](docs/DECISIONS.md) explains the alternatives. [Development guide](DEVELOPMENT.md#architecture) shows the dependency graph and [OpenAPI](docs/openapi.json) describes the HTTP contract.

[Contributing](CONTRIBUTING.md) · [Change history](CHANGELOG.md) · [MIT license](LICENSE)
