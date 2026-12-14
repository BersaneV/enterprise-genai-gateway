# Slice 5b evidence: tokens, answer cache, batches and concurrency

Every file here is produced by committed code; the commands reproduce them. Real-model runs are on 2026-12-14 on one
machine (Ollama, the models pinned in `tools/ollama-models.lock`, the corpus of `make demo-ingest`).

| File | What it shows | Produced by |
|---|---|---|
| `oracle-red.txt` | The oracle committed first fails against a skeleton with the signatures and no behaviour (assertions, missing fields and routes) | the commands in the file header |
| `oracle-mutations.md`, `oracle-mutations.json` | Every rule of slices 4, 5a and 5b switched off one by one; the tests that guard it must go red | `uv run python tools/mutation_proof.py` |
| `cache-demo.md`, `cache-demo-results.json` | With the real models: a repeated question served from the cache, a paraphrase hit, an analyst's cached answer not served to an employee, batches with per-item RBAC, and batch against one-by-one timing | `make demo-gateway` |
| `demo-transcript.md`, `demo-results.json`, `demo-NN-*.json` | The 11 routing, RBAC, fallback and limit scenarios of slice 5a, re-run on this code | `make demo-gateway` |
| `e2e-1-from-cache.png` | The screen for a fresh answer, an exact hit and a semantic hit; axe WCAG 2.1 AA reports no violation | `cd apps/web && npx playwright test e2e/slice-05b.spec.ts` (API simulated at the network edge) |
| `e2e-2-real-stack-cache.png` | The same question in a new conversation, served from the cache, on the real API, Postgres and Ollama; axe reports no violation | `cd apps/web && ANSWER_CACHE=on E2E_COLLECTION=corpus-hierarchical npx playwright test e2e/slice-05b-real.spec.ts` |

## When two requests share an answer

The cache scope is a hash of: collection, corpus version (a Postgres trigger bumps it on every write to `chunks`, from any
process), the caller's roles, the access policy, the documents asked for, the model asked for and the model catalog, the
length cap, both prompt templates, the guardrail policy version, the retrieval settings, the prompt limit and the
embedder. On top of that, the document domains of the cached passages are checked against the caller's roles again before
serving. Only questions that start a conversation read or write the cache. Never cached: blocked requests, clarifications,
"no evidence" answers and answers the output guardrail cut short.

## Limits you should know

* **Semantic matching can be wrong.** The default threshold (0.97, `qwen3-embedding:0.6b`) comes from a hand-made probe of
  6 paraphrase pairs (0.92 to 0.99) and 10 pairs of different questions (0.68 to 0.946; the closest: "public chatbot"
  against "approved internal chatbot"). The margin is thin and the sample tiny; it is not a measured precision. Identifiers,
  numbers (signed and in order) and negations must also be equal; numbers written as words ("thirty") are not compared,
  nor are swapped subjects. `SEMANTIC_CACHE_THRESHOLD=off` keeps exact matches only.
* **Hit rate was not measured**, and it is low by construction in places: the UI continues a conversation after the first
  question (follow-ups never use the cache), and an answer the lexical grounding check of slice 3 cuts short is not cached
  (in the employee batch of `cache-demo.md` one of the two allowed questions is asked again for that reason).
* **Answers are shared between users with the same roles.** A hit shows the stored text and passages under the new
  request's own question and id; a semantic hit's text was written for a similar question, not this one.
* **Batch parallelism was not tuned.** The one-by-one and batch timings are one measurement each and depend on how many
  requests Ollama serves at once; they are not a capacity plan. Identical questions inside one batch both call the model.
* **Token numbers** of a stream and of the prompt estimate use 4 characters per token; the sync route reports what the
  model reported. The prompt limit and the answer cut are enforced on that estimate.
* **Concurrency and quota are per process** in `ENV=local`. The limit covers the answer routes, jobs and batches, not
  `/v1/sql-answers` or the compliance reviews.
* **AWS:** no answer cache there yet (S3 Vectors has no corpus version to invalidate with). The Bedrock prompt cache point is
  checked on the wire with a botocore Stubber only: nothing ran against AWS, and the system prompt here is likely below the
  minimum prefix size of most models, so no saving is claimed.
* A cached answer keeps masked passages in the database until `make retention` purges entries older than 30 days.
