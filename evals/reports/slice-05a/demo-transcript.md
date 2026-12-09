# Gateway demo: real stack, real models

Date: 2026-12-09. Each row is a request to the running API (`POST /v1/answers`) made as a
development user.

| Scenario | What it shows | User | Status | Model | Route or refusal | As expected |
|---|---|---|---|---|---|---|
| 01-simple-analyst | a simple question goes to the small model | caio | 200 | qwen3.5:4b | simple request (complexity 0.07 < 0.50) | yes |
| 02-complex-analyst | a complex question goes to the large model | caio | 200 | gpt-oss:20b | complex request (complexity 0.89 >= 0.50) | yes |
| 03-complex-employee | the large model is not for employees: the small one answers and says why | ana | 200 | qwen3.5:4b | gpt-oss:20b is not permitted for your roles, so qwen3.5:4b was used. complex request (complexity 0.89 >= 0.50) | yes |
| 04-model-forbidden | naming a model the role may not use is a 403 | ana | 403 |  | model 'gpt-oss:20b' is not available to role(s) employee | yes |
| 05-document-forbidden | naming a document the role may not read is a 403 | ana | 403 |  | document 'files/policies/data-retention-schedule.csv' is not available to role(s) employee | yes |
| 06-catalog-edited | the catalog file was edited: the next request uses it, no restart | caio | 200 | granite4:3b | static routing: the catalog default | yes |
| 07-fallback | the selected model is not there: the gateway falls back and says so | caio | 200 | qwen3.5:4b | static routing: the catalog default (fell back from ghost:1b, tried qwen3.5:4b) | yes |
| 08-rate-limit-first | the first request of the window passes | caio | 200 | qwen3.5:4b | simple request (complexity 0.07 < 0.50) | yes |
| 09-rate-limit-second | the second one is a 429 with Retry-After | caio | 429 |  | rate limit exceeded: 1 requests per 3600 s; retry in 1401 s | yes |
| 10-quota-first | the token quota is checked before a call and billed after it | visitor | 200 | qwen3.5:4b | simple request (complexity 0.07 < 0.50) | yes |
| 11-quota-second | a spent token quota is a 429 | visitor | 429 |  | token quota exhausted: 259 of 100 tokens used in this 3600 s window; retry in 1400 s | yes |
