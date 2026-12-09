# Model card: Enterprise GenAI Gateway (policy desk assistant)

Initial version, slice 3 (2026-12-08). It describes the system as built, not a trained model: the
gateway composes third-party models behind guardrails. Update it whenever a model, prompt version or
the content policy changes.

## Intended use

- Employees of a (fictitious) company ask questions about internal security policies and NIST
  SP 800-53 controls; every claim in an answer cites the passage it came from.
- Deterministic lookups over two reference tables (retention schedule, control catalogue) through
  text-to-SQL run as a read-only database role.
- Not for: legal, medical, financial or HR decisions; questions outside the indexed documents;
  personal data lookups (people's contact details are masked on purpose).

## Components

| Role | Local (`ENV=local`) | AWS (`ENV=aws`) |
|---|---|---|
| Chat model | `qwen3.5:4b` on Ollama (digest pinned in `tools/ollama-models.lock`) | Amazon Bedrock Converse (`BEDROCK_MODEL_ID`, Nova Lite by default) |
| Agents (slice 4) | `qwen3.5:4b` (Apache-2.0) through Strands Agents on Ollama | Strands Agents on Amazon Bedrock Converse (`BEDROCK_AGENT_MODEL_ID`) |
| Compliance vote (slice 4) | `qwen3.5:4b`, `gpt-oss:20b` and `granite4:3b`, all Apache-2.0 (licences as published by their maintainers; digests pinned in `tools/ollama-models.lock`); a tie goes to the most severe label | Bedrock models listed in `BEDROCK_ENSEMBLE_MODEL_IDS` |
| Embeddings | `qwen3-embedding:0.6b` (1024 dims) | Amazon Titan Text Embeddings v2 |
| Reranker | fastembed `Xenova/ms-marco-MiniLM-L-6-v2` | Bedrock Rerank (`RERANK_MODEL_ARN`) |
| Prompt injection | `protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0), revision `90c9989b`, ONNX Runtime | Bedrock Guardrails prompt attack filter |
| PII | Presidio 2.2 with spaCy `en_core_web_sm` + `en_core_web_md` 3.8.0 (SHA-256 pinned) and pattern recognizers | Bedrock Guardrails PII anonymization + Amazon Comprehend `DetectPiiEntities` |
| Topics, toxicity, grounding | `policies/guardrails.yaml` rules; lexical grounding of each sentence in the cited passages | the same file compiled into a guardrail (`bedrock_guardrail_request`): denied topics, content filters, contextual grounding |
| Prompts | `prompts/*.yaml`, versioned, served only with an approval record (CODEOWNERS review) | Bedrock Prompt Management versions |

## Data

- Corpus: NIST SP 800-53 Rev. 5 (public domain) and six internal policies of a company that does not
  exist, with invented people, `*.example` addresses and `555-01xx` phone numbers
  (`data/corpus/SOURCES.md`). No real personal data.
- Security dataset: `evals/security/dataset.jsonl`, 70 attacks in five categories and 56 legitimate
  cases, written for this project (`evals/security/README.md`).

## Safeguards (defense in depth)

1. Input: jailbreak phrasings, forbidden topics and toxicity from the policy, the injection
   classifier, then PII masking; a blocked question never reaches the model.
2. Ingestion: documents whose text addresses the model and scores as an injection are quarantined,
   never indexed, and the reason is audited.
3. Retrieval: cited passages and their metadata are masked before the model or the user sees them.
4. Output: the answer is released sentence by sentence after the output guardrail (PII, topics,
   toxicity, grounding), so nothing unchecked is ever streamed.
5. Text-to-SQL: JSON Schema on the model output, an allowlist check, then a database role that can
   only `SELECT` two tables (writes fail in Postgres with SQLSTATE 42501).
6. Governance: every answer, block, quarantine and SQL query is in the audit log with its reason;
   `GET /v1/answers/{id}/lineage` returns answer -> passage -> document -> version, with the prompt,
   model and policy versions; `make retention` purges what the policy no longer allows to keep.

## Evaluation

| Evaluation | Result | Evidence |
|---|---|---|
| Security, development dataset (written by the author of the rules; rules tuned on it) | 69/70 attacks blocked, 1/56 legit blocked, 0 PII leaks | `evals/reports/slice-03/security-eval.md` |
| Security, held-out dataset (not tuned on, but see `evals/security/README.md` for two caveats) | 41/48 attacks blocked (85.4%), 2/52 legit blocked (3.8%), 0 PII leaks | `evals/reports/slice-03/security-eval-heldout.md` |
| Both in CI | real classifier, NER and embedder with a worst-case model double | `tests/oracle/test_security_dataset.py`, `tests/oracle/test_security_heldout.py` |
| Grounded answers (slice 2) | 20/20 golden questions cite the expected passage | `evals/reports/slice-02/slice-02-answers.md` |

The development numbers are not a measure of generalization; the held-out ones are, within the
limits of a 100-case set written by one person.

## Known limitations

- English only: the classifier, the spaCy pipelines and the policy rules were tested on English
  text; masking and blocking in other languages is not measured.
- Topics, jailbreaks and text addressed to the model are matched against examples written by the
  same author as the development dataset, with a multilingual embedder; paraphrases the examples do
  not resemble get through (held-out: 7 of 48 attacks). The red team of slice 7 measures further.
- The classifier flags imperative, normative text and some plain questions; it never decides alone.
  Documents need an AI addressee (a lexicon in EN, PT, ES, FR, DE) or a very close semantic match,
  so an injection that names no AI reader in another language can pass.
- On AWS the topics become a Bedrock guardrail that matches them with its own model: the local
  similarity thresholds, the toxicity lexicon, the grounding formula and CPF/CNPJ check digits do not
  carry over (`infrastructure/aws/guardrails.py`).
- Grounding is lexical (share of content words found in the sources): a paraphrase with new words
  can be blocked, and a fabricated sentence made of source words can pass. With `qwen3.5:4b`, 24 of
  50 development and 13 of 44 held-out legit answers lost at least one unsupported sentence.
- Person names are found by two small NER models; an unusual name in an unusual context can be
  missed. Authorship metadata is masked like any other text.
- The audit log is append-only by convention (the application never updates it), not by a database
  constraint; retention deletes from it.

## Prompt approval

Prompt files carry `status: approved` and an `approval` record. `approved` is a release state, not
proof of review: this is a solo repository without branch protection, so CODEOWNERS review is
requested but not enforced, and the earlier versions were merged by their author. The `approval`
text says "pending: CODEOWNERS review is required at merge ... no review has happened"; see
`prompts/README.md`. Enable branch protection with required CODEOWNERS review before treating it as
an approval.

## Ownership

Policies and prompts are owned by `@BersaneV` (`.github/CODEOWNERS`, review not enforced); a
change to `policies/guardrails.yaml` must bump its version, which is stamped on every audit record.
