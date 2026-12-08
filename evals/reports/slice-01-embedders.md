# Slice 1 embedder comparison

Date: 2026-12-08. Same corpus (parsed once), semantic chunking (800 chars), a
fresh in-memory index per embedder, golden set `evals/golden/slice-01.json`, top 5.

| Embedder | Dims | Hit rate | MRR | Query ms (embed + search) | Corpus embed s |
|---|---|---|---|---|---|
| `ollama/qwen3-embedding:0.6b` | 1024 | 1.00 | 0.90 | 19 | 4.6 |
| `ollama/mxbai-embed-large` | 1024 | 1.00 | 0.90 | 28 | 6.0 |
| `hashing (CI)` (baseline) | 1024 | 1.00 | 0.92 | 9 | 0.1 |

**Chosen: `ollama/qwen3-embedding:0.6b`** (best hit rate, then MRR, then query latency, among model
candidates). The hashing baseline is lexical: it scores well here because the golden
queries reuse the documents' words. CI uses it; it is never chosen for real retrieval.
