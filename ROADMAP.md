# Implementation map

The numbers in file paths identify development milestones. Use [the coverage map](docs/coverage.md) for the detailed AWS AIP-C01 mapping. A local test with a simulated AWS adapter does not verify a live AWS deployment.

| Milestone | Evidence on main |
|---|---|
| 1 · Document ingestion and indexing | [Retrieval](evals/reports/slice-01-retrieval.md) |
| 2 · Answers with sources | [Evaluation](evals/reports/slice-02/README.md) |
| 3 · Content and access rules | [Reports](evals/reports/slice-03/) |
| 4 · Multi-agent review | [Approval and refusal](evals/reports/slice-04/README.md) |
| 5a · Routing and resilience | [Benchmark](evals/reports/slice-05a/bench.md) |

## In development

The [cache and batch experiment](https://github.com/BersaneV/enterprise-genai-gateway/blob/f58a48493ff4ae378f6025b634d4389058f84126/evals/reports/slice-05b/cache-demo.md) lives on a separate development revision. One local request took 2.44 s, its exact repeat took 0.06 s and a paraphrase took 0.09 s. These are single observations, not a service-level target.
