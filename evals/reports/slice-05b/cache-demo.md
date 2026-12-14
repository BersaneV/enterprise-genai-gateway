# Cache and batch demo: real stack, real models

Date: 2026-12-14. Requests to the running API as development users (`ana`: employee, `caio`:
compliance analyst). Seconds are one measurement each, on one machine.

| Scenario | What it shows | User | Served by | Tokens in / out | s | As expected |
|---|---|---|---|---|---|---|
| 01-first | a new question calls the model | caio | model qwen3.5:4b | 827 / 109 | 2.44 | yes |
| 02-repeat | the same question comes from the cache | caio | cache (exact, 1.0) | 0 / 0 | 0.06 | yes |
| 03-paraphrase | a paraphrase hits | caio | cache (semantic, 0.9838) | 0 / 0 | 0.09 | yes |
| 04-restricted | an analyst reads a records document | caio | model qwen3.5:4b | 414 / 106 | 3.21 | yes |
| 05-restricted-repeat | and gets it again from cache | caio | cache (exact, 1.0) | 0 / 0 | 0.05 | yes |
| 06-other-role | an employee never gets the analyst's cached answer | ana | model qwen3.5:4b | 214 / 41 | 1.0 | yes |

Batches (`POST /v1/answer-batches` as `ana`): an allowed question, a model her role may not use, a document she may not read, another allowed question.

| Batch | Item statuses | From cache | s | As expected |
|---|---|---|---|---|
| 07-batch | [200, 403, 403, 200] | [False, False, False, False] | 6.69 | yes |
| 08-batch-again | [200, 403, 403, 200] | [True, False, False, False] | 3.64 | yes |

Throughput, 4 questions none of them cached: one by one 9.85 s (338 output tokens), as one batch 7.37 s (338 output tokens).
