# Enterprise GenAI Gateway & Agentic RAG

A multi-agent enterprise assistant for technical and compliance documents, built to demonstrate, skill by skill,
everything the **AWS Certified Generative AI Developer – Professional (AIP-C01)** exam covers, at zero cost.

**Dual mode.** The same code runs on a free local stack (`ENV=local`: Ollama, pgvector, Presidio, Phoenix) or on
Amazon Bedrock and managed AWS services (`ENV=aws`). The AWS side is infrastructure as code, synthesized and
security-checked in CI, never left running.

> Status: **slice 0 of 10**, project skeleton. Features land slice by slice; [`docs/coverage.md`](docs/coverage.md)
> shows which of the guide's 98 skills are done and where the evidence is.

## Quick start

Requires Docker, [uv](https://docs.astral.sh/uv/) and Node.js 22 (for the CDK CLI).

```bash
make install   # Python 3.12 deps for app and infra
make up        # Postgres + pgvector, Phoenix (http://localhost:6006)
make check     # lint, mypy --strict, architecture contract, tests, coverage map, cdk synth + cdk-nag + checkov
```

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
| `docs/coverage.md` | The 98 AIP-C01 skills → slice → evidence |

## License

[MIT](LICENSE)
