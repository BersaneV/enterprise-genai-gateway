# Model benchmark: quality x cost x latency

Date: 2026-12-09. 20 golden questions (`evals/golden/slice-02.json`; the ones the content policy blocks are not scored) and 3 outside the corpus.

Each model answered the same questions through the gateway (retrieval and prompts are
identical, only the model changes). **Quality** is the share of in-corpus questions whose
answer is grounded, cites the passage the golden case expects and carries a `[n]` source
marker (questions the content policy blocks before any model runs are not scored); it
does not judge the prose. **Cost** applies the *illustrative* reference prices of
`policies/models.yaml` to the tokens the models reported (local models are not billed).
Tokens and cost are per question that reached a model: the scored in-corpus questions plus
the ones outside the corpus (blocked questions never reach one).
Latency is the whole RAG answer (plan call + answer call) on this machine; the first
question of each model also pays for loading it into memory.

| Model | Tier | Quality | Cited | Refused out-of-corpus | p50 s | p95 s | Tokens in / out per question | Ref. cost per 1k questions (USD) | Blocked by policy | Failed | Call errors |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `granite4:3b` | small | 17/19 (89%) | 17/19 | 3/3 | 2.5 | 4.2 | 604 / 69 | 0.044 | 1 | 0 | 0 |
| `qwen3.5:4b` | small | 18/19 (95%) | 18/19 | 3/3 | 4.3 | 5.6 | 641 / 122 | 0.113 | 1 | 0 | 0 |
| `gpt-oss:20b` | large | 16/19 (84%) | 18/19 | 3/3 | 7.2 | 11.5 | 715 / 183 | 1.048 | 1 | 0 | 0 |

## The complexity score on hand-labelled requests

Threshold 0.50: 12/12 labelled requests
fall on the side of their label (below = simple, at or above = complex).

| Label | Score | Request |
|---|---|---|
| simple | 0.06 | How often must passwords be rotated? |
| simple | 0.05 | Who approves a policy exception? |
| simple | 0.07 | How long are security audit logs retained? |
| simple | 0.06 | What is the SEV-1 notification window? |
| simple | 0.07 | Is multi-factor authentication required for the VPN? |
| simple | 0.07 | Where is the incident response runbook kept? |
| complex | 0.75 | Compare the lockout rules of the password standard with NIST AC-7 and explain every gap. |
| complex | 0.78 | Analyze the trade-offs between retaining payroll records for seven years and minimizing personal data, then recommend a policy. |
| complex | 0.83 | Explain step by step how an incident is escalated, why each step exists, and what would change if the breach involved a processor. |
| complex | 0.81 | Summarize the differences between the retention schedule and the records policy, evaluate the risks of each and propose a remediation plan. |
| complex | 0.80 | Assess whether our incident-response runbook satisfies AC-7 and IR-6, justify the verdict and list the gaps in order of risk. |
| complex | 0.77 | Why does the audit log retention differ between policies, and what are the implications of aligning them? |
