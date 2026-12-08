# Slice 1 retrieval evaluation

Date: 2026-12-08. Embedder: `ollama/qwen3-embedding:0.6b`.
Golden set: `evals/golden/slice-01.json` (15 queries).
A case hits when the expected passage of the expected document is in the top k.

| Collection (chunking) | k | Hit rate | MRR |
|---|---|---|---|
| corpus-fixed | 5 | 1.00 | 0.76 |
| corpus-semantic | 5 | 1.00 | 0.90 |
| corpus-hierarchical | 5 | 1.00 | 0.92 |

## Misses

None.
