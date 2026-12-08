# Slice 2 evidence: RAG, API and interface

All files here come from runs on the local stack (`make up`, Ollama 0.40.21 with `qwen3.5:4b` for
chat and `qwen3-embedding:0.6b` for embeddings, fastembed `Xenova/ms-marco-MiniLM-L-6-v2` for
rerank, collection `corpus-hierarchical` from `make demo-ingest`), on 2026-12-08.

| File | What it shows | Produced by |
|---|---|---|
| `slice-02-answers.md` / `.json` | Proof of concept: 20 golden questions, expected passage cited in 20/20 (all at rank 1), 3/3 out-of-corpus questions refused, p50 3.3 s, p95 4.5 s | `make eval-answers` |
| `api-answer.json` | Synchronous answer (`POST /v1/answers`): answer, citations, confidence, plan, prompt version | curl |
| `api-stream.sse` | Server-sent events (`POST /v1/answers/stream`): `plan`, `sources`, 62 `token`, `done` | curl -N |
| `api-job.json` | Asynchronous job (`POST /v1/answer-jobs` then `GET /v1/answer-jobs/{id}`): succeeded | curl |
| `api-no-evidence.json` | Question outside the corpus: `grounded: false`, no citations | curl |
| `api-422.json` | Request validation: `max_tokens: 0` rejected | curl |
| `e2e-1..6-*.png` | Playwright journey: empty state, upload indexed, answer while streaming, final answer, citation opening the highlighted passage of the uploaded document, no evidence | `make e2e` |

## Retrieval tuning found by the real-model run

The first `make eval-answers` run cited the right passage in 18/20 (0.90). Two causes, both fixed
and covered by tests:

1. The reranker scored passages against the planner's rewrite. For "Am I allowed to store customer
   records on a USB drive?" qwen3.5 rewrote it as "USB drive storage of customer records NIST SP
   800-53 controls", and the correct passage fell from 0.994 (scored on the user's words) to 0.011.
   Now the first turn is reranked on the user's question; the rewrite is used only to resolve a
   follow-up (`application/rag.py`).
2. The user's own question was not among the searched queries, so "How long should restored systems
   be monitored...?" never reached the candidate pool. Now the original question is always searched
   and fused (RRF) with the rewrite, expansions and sub-questions (`QueryPlan.queries`).

The planner prompt also got version 1.1.0 (keep the user's wording, never invent control ids; 1.0.0
had produced "SIU-2"), added as a new approved version rather than an edit (`prompts/query-planner.yaml`).
After the fixes: 20/20.
