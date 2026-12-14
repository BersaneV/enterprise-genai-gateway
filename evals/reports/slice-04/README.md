# Compliance review demo and evidence

The example company's password standard specifies account lockout after five failed logon attempts. The internal baseline for the demo allows at most three consecutive failed attempts. The review checks the standard against that baseline and asks whether to open a ticket. The company chose the three-attempt limit for this scenario under NIST AC-7. [Password standard](../../../data/corpus/files/policies/password-standard.png)

[12-second preview](approval-preview.mp4) · [90-second walkthrough](../../../docs/review-demo.mp4) · [Recorded Ollama transcript](demo-transcript.md)

## What the preview shows

| State | What the reviewer sees |
|---|---|
| [Pending](e2e-1-approval-pending.png) | The proposed `create_ticket` call, including the title, description and severity, waits for a decision. |
| [Approved](e2e-2-approved.png) | The review shows the tool trail and confirms ticket creation. |
| [Declined](e2e-3-denied.png) | The review ends with a message that no ticket was created. |

Both preview formats use the same Playwright screenshots. Playwright simulated the API for these captures. The Ollama transcript and JSON record a separate run of the agent workflow against the mock legacy service.

## Run it locally

Complete the [local model setup](../../../README.md#quick-start) through `make demo-ingest`, then run this command from the repository root.

```bash
make demo-agents ATTEMPTS=3
```

The command writes the transcript and structured results to this directory. Use those files to check that the workflow paused before creating a ticket and that the ticket count only increased on approval.

## Evidence files

| File | What it shows | Produced by |
|---|---|---|
| `demo-transcript.md`, `demo-results.json` | The compliance review with the **real models** (Ollama): research through the MCP servers, a SQL query, a proposed ticket, the pause, the human yes (ticket created in the legacy system) and the human no (nothing created), 3 attempts per path | `make demo-agents ATTEMPTS=3` |
| `oracle-red.txt` | The oracle committed first (`4a09daf`) fails before the implementation exists: 5 test modules cannot import, and 19 of the 26 text-to-SQL session tests fail | the command in the file header |
| `oracle-mutations.md`, `oracle-mutations.json` | 38 rules switched off one by one; the tests that guard each must go red (all 38 did) | `uv run python tools/mutation_proof.py` |
| `e2e-1-approval-pending.png`, `e2e-2-approved.png`, `e2e-3-denied.png`, `e2e-4-two-approvals.png` | The approval screen in its states. Axe WCAG 2.1 AA reported no violations in the empty form, pending approval, validation message, approved, declined and two-pending-approval states. | `make e2e` (spec `apps/web/e2e/slice-04.spec.ts`, API simulated at the network edge) |

## Real-model result

Recalculate mean, median and nearest-rank p95 from the six stored runs with `python3 evals/reports/slice-04/summarize.py` from the repository root. For three observations per path p95 equals the maximum. Durations describe the entire scripted workflow, including the decision step.

Agents on `qwen3.5:4b` (supervisor, researcher, analyst, writer); the compliance verdict is a vote of
`qwen3.5:4b`, `gpt-oss:20b` and `granite4:3b`. Date 2026-12-09, 3 attempts per path:

| Path | Passed | Mean time |
|---|---|---|
| approve (pause, yes, ticket created exactly once) | 3/3 | 102.4 s |
| deny (pause, no, no ticket) | 3/3 | 98.7 s |

"Passed" means the **flow** held: the review paused with no ticket in the legacy system, the decision was applied,
and the system ended in the right state. It does not mean the finding is correct. In the transcript the researcher
cites `access-review-standard.pdf` and never the password standard (which says 5 attempts), and its compliance
database query returns no rows (it asks `security_controls`, a table of NIST controls, about the organisation's
password standard), so the ticket text is plausible rather than precise. A 4B model is weak at choosing sources; the platform's guarantees
(approval before effect, audit, limits) do not depend on it.

Earlier attempts of the same session, kept for honesty:

* First run (question without an explicit baseline): the approve path failed 1/1 because the model judged the standard
  compliant and proposed no ticket, so the human decision was never needed. The demo question now states the baseline.
* `qwen3-vl:4b` as the third voter abstained every time (it reasons past any token cap, even 3000 tokens, ignoring
  `think: false`); it was replaced by `granite4:3b` (Apache-2.0, 2.1 GB, valid JSON in 4 s).

## What was not verified

* No call to AWS. The Bedrock adapter ran against ConverseStream frames faked on the wire. The S3 session memory is
  covered with moto (`tests/test_s3_sessions.py`: the objects are written and the next run of the same session sees
  the conversation, another session does not); the EventBridge publisher is covered by a botocore Stubber.
* Reviews and paused runs live in the API process memory, without bounds; a restart loses them (audit events survive).
* The approver is a name typed on the screen and recorded as given: production authentication is out of scope.
* Limits per mode: the supervisor enforces turns, total tokens and time; a Graph enforces nodes and time, and the time
  is checked **between nodes** (a single slow node is not interrupted); a Swarm enforces nodes, handoffs and time
  (between nodes, and each node is bounded by the same time). The API refuses (422) a limit the chosen mode does not
  enforce instead of ignoring it.
* Accepted as pending, not fixed in this slice:
  * `query_compliance_db` has no per-role access control (slice 5);
  * the approval token has no expiry, and after the approved call is resumed it is visible in the model's context;
  * the webhook signature covers the body only (no timestamp), so a captured valid event can be replayed.
