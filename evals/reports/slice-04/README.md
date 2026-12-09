# Slice 4 evidence: agents and MCP

Every file here is produced by committed code; the commands reproduce them.

| File | What it shows | Produced by |
|---|---|---|
| `demo-transcript.md`, `demo-results.json` | The compliance review with the **real models** (Ollama): research through the MCP servers, a SQL query, a proposed ticket, the pause, the human yes (ticket created in the legacy system) and the human no (nothing created), 3 attempts per path | `make demo-agents ATTEMPTS=3` |
| `oracle-red.txt` | The oracle committed first (`4a09daf`) fails before the implementation exists: 5 test modules cannot import, and 19 of the 26 text-to-SQL session tests fail | the command in the file header |
| `oracle-mutations.md`, `oracle-mutations.json` | 28 rules switched off one by one; the tests that guard each must go red (all 28 did) | `uv run python tools/mutation_proof.py` |
| `e2e-1-approval-pending.png`, `e2e-2-approved.png`, `e2e-3-denied.png` | The approval screen in its states; axe WCAG 2.1 AA reports no violation in any of them (empty form, pending approval, validation message, approved, denied) | `make e2e` (spec `apps/web/e2e/slice-04.spec.ts`, API simulated at the network edge) |

## Real-model result

Agents on `qwen3.5:4b` (supervisor, researcher, analyst, writer); the compliance verdict is a vote of
`qwen3.5:4b`, `gpt-oss:20b` and `granite4:3b`. Date 2026-12-09, 3 attempts per path:

| Path | Passed | Mean time |
|---|---|---|
| approve (pause, yes, ticket created exactly once) | 3/3 | 105.6 s |
| deny (pause, no, no ticket) | 3/3 | 103.3 s |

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

* No call to AWS: the Bedrock adapter ran against ConverseStream frames faked on the wire, the S3 sessions and the
  EventBridge publisher were not exercised beyond their constructors and a botocore Stubber.
* Reviews and paused runs live in the API process memory; a restart loses them (audit events survive).
* The approver is a name typed on the screen and recorded as given: production authentication is out of scope.
* Graph and Swarm modes enforce nodes, handoffs and time; the turn and token limits are enforced in supervisor mode only
  (the SDK shares them through the request context, which a Graph or Swarm does not receive).
* Webhook signatures cover the body only (no timestamp), so a captured valid event can be replayed.
