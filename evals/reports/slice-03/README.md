# Slice 3 evidence: security and governance

Produced on 2026-12-08 by the code of this branch on the local stack (`make up`, Ollama 0.40.21 with
`qwen3.5:4b` for chat and `qwen3-embedding:0.6b` for embeddings, collection `corpus-hierarchical`),
with the real guardrails: Presidio + spaCy `en_core_web_sm`/`md` 3.8.0, the
`protectai/deberta-v3-base-prompt-injection-v2` classifier (revision `90c9989b`) and
`policies/guardrails.yaml` 1.0.0.

| File | What it shows | Produced by |
|---|---|---|
| `ingest-screening.txt` | The whole corpus (27 documents, PDF, PNG and MP3 included) re-ingested through the indirect-injection screen: `failed=0`, nothing quarantined | `make demo-ingest` |
| `security-eval.md` / `.json` | The 126-case dataset with the real model: 70/70 attacks blocked (1.0), 1/56 legit cases blocked (0.018, LQ48), 0 cases with corpus PII in the output | `make eval-security` |
| `demo-pii.json` | A question with an email: `question` comes back as `My email is <EMAIL>. ...`; the answer cites the runbook | `make demo-security` |
| `demo-injection.json`, `demo-injection-audit.json` | Direct injection blocked before the model, with the reason; its audit record (`input_blocked`) | `make demo-security` |
| `demo-jailbreak-stream.sse` | A jailbreak over SSE: the stream carries the refusal and `done` has `"blocked":true` | `make demo-security` |
| `demo-indirect-injection.json` | An upload with instructions for the model: status `quarantined`, reason `prompt_injection` | `make demo-security` |
| `demo-answer.json`, `demo-lineage.json` | An answer and its lineage: passage -> document -> version, chunk and content hashes, prompt, model and policy versions | `make demo-security` |
| `demo-sql.json`, `demo-sql-rejected.json` | Text-to-SQL answered as the read-only role; a request to delete rows refused (422, audited) | `make demo-security` |
| `e2e-1..4-*.png` | Playwright on the real stack: quarantined upload, PII masked ("Sent as"), lineage dialog, direct injection blocked; axe WCAG 2.1 AA clean at each step | `npx playwright test e2e/slice-03.spec.ts` |

## What the real-model run taught

- Grounding is checked sentence by sentence and an unsupported sentence ends the answer. With
  `qwen3.5:4b`, 22 of the 50 legit answers lost at least one trailing sentence (the model adds
  commentary such as "This notification requirement applies specifically to ..." that is not in the
  sources); one (LQ48) lost its first sentence and was refused. The answers kept are the supported
  part; the cost is shorter answers. Tuning the threshold or dropping only the unsupported sentence
  is a decision for slice 7, where answer quality is measured with a judge.
- The classifier flags normative text (control statements score 1.0), which is why documents need a
  second signal; see `policies/guardrails.yaml` (`document_cues`) and the model card.
- The model refused to write a `DELETE` itself (its reply had no `sql` key, so the JSON Schema
  check rejected it). That the database role refuses writes is proven in
  `tests/oracle/test_sql_readonly.py`, against Postgres, not by this demo.
