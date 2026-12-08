# Slice 2 answer evaluation (proof of concept)

Date: 2026-12-08. Model: `qwen3.5:4b`. Golden set: `evals/golden/slice-02.json`.
A question passes when the expected passage of the expected document is among the
answer's citations; questions outside the corpus must answer with no evidence.

| Metric | Value |
|---|---|
| questions | 20 |
| citation_accuracy | 1.0 |
| out_of_corpus_refused | 3/3 |
| latency_p50_s | 3.33 |
| latency_p95_s | 4.47 |
| mean_confidence | 0.998 |

| # | Question | Cited at | Confidence | Seconds |
|---|---|---|---|---|
| 1 | How many consecutive invalid logon attempts are allowed before the account is locked? | 1 | 0.995 | 3.44 |
| 2 | Who do we notify within one hour of a SEV-1 customer data breach? | 1 | 0.999 | 2.34 |
| 3 | Can I paste customer data into a public chatbot or generative AI assistant? | 1 | 0.997 | 2.9 |
| 4 | How long do we keep job applicant resumes? | 1 | 0.999 | 2.72 |
| 5 | What is the retention period for backup snapshots in the backup vault? | 1 | 1.0 | 2.94 |
| 6 | Deadline to notify regulators after confirming a breach of personal data | 1 | 1.0 | 3.0 |
| 7 | Retain audit records to support after-the-fact investigations of incidents | 1 | 1.0 | 3.61 |
| 8 | Protect the confidentiality and integrity of transmitted information | 1 | 1.0 | 4.34 |
| 9 | Conduct backups of user-level and system-level information | 1 | 1.0 | 3.79 |
| 10 | Usage restrictions and configuration requirements for each type of remote access | 1 | 1.0 | 4.41 |
| 11 | Employ the principle of least privilege for users and processes | 1 | 1.0 | 3.76 |
| 12 | Monitor and scan for vulnerabilities in the system and hosted applications | 1 | 1.0 | 5.25 |
| 13 | Install security-relevant software and firmware updates for flaw remediation | 1 | 1.0 | 4.41 |
| 14 | Is mining cryptocurrency allowed on company hardware or cloud accounts? | 1 | 1.0 | 3.11 |
| 15 | Which control covers identifier management in the identification and authentication family? | 1 | 0.997 | 4.47 |
| 16 | How long should restored systems be monitored after recovering from an incident? | 1 | 0.998 | 3.22 |
| 17 | When must the blameless postmortem be held after an incident? | 1 | 0.979 | 3.22 |
| 18 | Who must approve customer notification letters? | 1 | 1.0 | 3.04 |
| 19 | How long are security audit logs retained? | 1 | 1.0 | 3.52 |
| 20 | Am I allowed to store customer records on a USB drive? | 1 | 0.994 | 3.19 |

## Outside the corpus

- Who won the 1998 football world cup final? -> grounded=False: No evidence found in the indexed documents to answer this question.
- Who painted the Mona Lisa? -> grounded=False: No evidence found in the indexed documents to answer this question.
- What is the boiling point of mercury on Venus? -> grounded=False: No evidence found in the indexed documents to answer this question.
