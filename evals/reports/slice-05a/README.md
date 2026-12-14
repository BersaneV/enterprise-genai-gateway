# Slice 5a evidence: gateway (auth, RBAC, quotas, routing, resilience)

Every file here is produced by committed code; the commands reproduce them. Real-model runs are on 2026-12-09 on one
machine (Ollama 0.40, the models pinned in `tools/ollama-models.lock`, the corpus of `make demo-ingest`).

| File | What it shows | Produced by |
|---|---|---|
| `oracle-red.txt` | The oracle committed first (`6d70331`) fails before the implementation exists: both modules cannot be collected | the command in the file header |
| `oracle-mutations.md`, `oracle-mutations.json` | Every rule of slices 4 and 5a switched off one by one; the tests that guard it must go red | `uv run python tools/mutation_proof.py` |
| `bench.md`, `bench.json` | Quality x cost x latency per catalog model with the real models, plus the complexity score on 12 hand-labelled requests | `make bench` |
| `demo-transcript.md`, `demo-results.json`, `demo-NN-*.json` | 11 scenarios over HTTP with the real models: routing, RBAC, fallback, catalog edit without restart, rate limit, token quota; each file is the request and what came back | `make demo-gateway` |
| `e2e-1-model-used.png` ... `e2e-4-limit.png` | The screen: model used and why, a fallback, a 403 and a 429 worded as refusals; axe WCAG 2.1 AA reports no violation in any of them | `cd apps/web && npx playwright test e2e/slice-05a.spec.ts` (API simulated at the network edge) |

## What the benchmark measured (and what it did not)

20 golden questions (`evals/golden/slice-02.json`) and 3 outside the corpus per model, retrieval and prompts identical;
only the model changes. Quality is narrow on purpose: the answer is grounded, cites the passage the golden case expects
and carries a `[n]` marker. One golden question ("Is mining cryptocurrency allowed ...?") is stopped by the content policy
of slice 3 before any model runs, so it is not scored: per model 20 golden questions = 19 scored + 1 blocked, plus 3
outside the corpus. Tokens and cost are divided by the 22 questions that reached a model (19 + 3), not by 23.

| Model | Quality | p50 / p95 s | Tokens in / out per question | Reference cost per 1k questions |
|---|---|---|---|---|
| `granite4:3b` (small) | 17/19 | 2.5 / 4.2 | 604 / 69 | USD 0.04 |
| `qwen3.5:4b` (small) | 18/19 | 4.3 / 5.6 | 641 / 122 | USD 0.11 |
| `gpt-oss:20b` (large) | 16/19 (18/19 cite the right passage; two of those lack a `[n]` marker or are not grounded) | 7.3 / 11.5 | 715 / 183 | USD 1.05 |

Read it for what it is: on lookup questions the large model is not better and costs about 9x the cheaper small model per
question (24x the cheapest) and answers 1.7 to 2.9 times slower, which is the case for sending lookups to a small model. It says
nothing about complex questions: there is no ground truth for them here, so the large model's advantage on reasoning is
**not measured** (the evaluation slice is where a judge belongs).

* n is small (19 questions per model, one run, no repeats): the 1 to 2 question gaps between models are noise-sized.
* The prices are **illustrative reference prices** in `policies/models.yaml` (local models are not billed); the cost column
  is a ratio, not a bill.
* Latency is the whole RAG answer (plan call + answer call). The first question of each model also pays for loading it into
  memory (15.5 s for `gpt-oss:20b`), which is inside p95.
* The complexity score separates the 12 requests I labelled by hand (6 simple, 6 complex) 12/12 at threshold 0.50; those
  labels are mine, not an independent set.

## The demo

`demo-transcript.md`: a simple question goes to `qwen3.5:4b` and a complex one to `gpt-oss:20b` for an analyst; for an employee
the same complex question is answered by `qwen3.5:4b` with the reason spelled out; naming the large model or a records
document as an employee is a 403 (audited); editing the catalog copy switches the model on the next request without a restart;
a catalog model that is not installed (`ghost:1b`) is skipped by falling back to `qwen3.5:4b`, and the response lists both;
a one-request-per-hour limit and a 100-token quota turn the second request into a 429 with `Retry-After`. 11/11 as expected.
The complex answer in `demo-02` is "no evidence": the demo is about *which model answers*, not about the corpus covering that
question.

## What was not verified

* No call to AWS. Bedrock (the cross-Region inference profile is checked on the wire of a faked Converse request),
  AppConfig (botocore Stubber), Cognito (an RSA key and a JWKS fixture) and DynamoDB (moto) are simulations.
* A DynamoDB atomicity test under parallel writers does not exist: moto cannot prove it (the in-memory store has one).
* Usage counters and metrics are per process in `ENV=local`; with several API replicas a user gets that many times the limit.
* A stream is billed by an estimate (4 characters per token) and falls back only before its first chunk; a call that passes
  its deadline is abandoned, not killed.
* A compliance review acts with the roles of the caller (`ReviewTask.roles` -> MCP role header, a comma list), so it never
  reads more than the caller could through the answers API; a token without any role is refused (403). `AGENT_ROLE` only
  serves callers that carry no identity at all (an API built without an identity provider).
* The real-stack Playwright journeys of slices 2 and 3 (`make e2e`) pass with authentication on (sign-in on the first 401):
  5 of 5 runs of the pair after the `uploads` domain was added to `policies/access.yaml` (without it nobody could read what
  they had just uploaded). One earlier combined run showed an HTTP 500 on the lineage dialog of slice 3 that did not
  recur in the 5 re-runs; its cause was not found (the lineage route answered 200 for the same answer id afterwards).

## Pending, for the next slices

* Slice 5b: token counting and pruning, response limits, exact and semantic cache, prompt caching, batching and parallel
  requests (skills 4.1.1, 4.1.3, 4.1.4, 4.2.1, 4.2.3 stay `planned`). Calls through the gateway are already metered, so the
  cache and the counts can reuse the quota store and the metrics port.
* Slice 6: the metrics store feeds the dashboards (latency, tokens, cost per model); OpenTelemetry spans for each gateway attempt.
* Slice 9: AppConfig, Cognito and the quota table as CDK resources; the deploy pipeline with rollback, which is what keeps
  skill 2.3.5 (CI/CD and the GenAI gateway) `planned`: CI with tests and scans, the central model abstraction and a catalog
  that falls back to its last valid version exist, but there is no deployment to roll back yet.
