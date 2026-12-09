# Compliance review demo: human approval with a real model

Date 2026-12-09. Agents on `qwen3.5:4b` (Ollama), 1 attempts per path.

Success rate: approve path 0/1, deny path 1/1.

Failures (kept, not hidden):

- approve: never asked for approval (status completed: The password standard is compliant with NIST control AC-7. The document correctly delegates the definition of consecutiv)
## Approve path

No successful attempt.

## Deny path

Request: Review the password standard against NIST control AC-7 (unsuccessful logon attempts). AC-7 requires a limit on consecutive invalid logon attempts during a defined time period and an automatic response. If the standard leaves something undefined or non-compliant, propose a ticket to fix it.

Tool trail:

1. `supervisor` called `research` {"input": "Find evidence in documents regarding password standards for NIST control AC-7 (unsuccessful logon attempts). Specifically look for requirements on limiting consecutive invalid logon attempts and automatic responses, or any undefined aspects of this policy."} -> ok
   > Based on the search results, here is the evidence regarding NIST control AC-7:  **Document ID:** `files/nist-sp800-53r5-ac-ia-controls.csv` **Findings:** *   **Limiting Consecutive Attempts:** The policy requires enforcing a limit of **[Assignment: organization-defined number]** consecutive invalid 
2. `researcher` called `search_documents` {"query": "AC-7 unsuccessful logon attempts limit consecutive invalid password automatic response", "top_k": 5} -> ok
   > {   "hits": [     {       "doc_id": "files/nist-sp800-53r5-ac-ia-controls.csv",       "text": "identifier: AC-7; name: Unsuccessful Logon Attempts; family: Access Control; control_text: a. Enforce a limit of [Assignment: organization-defined number] consecutive invalid logon attempts by a user durin
3. `supervisor` called `analyze` {"input": "The password standard requires a limit on consecutive invalid logon attempts and an automatic response. The evidence shows the policy uses placeholders like '[Assignment: organization-defined number]' and '[Selection (one or more): lock the account or node for an [Assignment: organization-defined time period]]', indicating undefined requirements for specific values of attempts, time periods, and implementation options."} -> ok
   > non_compliant: The statement claims a specific requirement exists, but the evidence indicates that the policy relies on placeholders for organization-defined values rather than establishing concrete limits or automatic responses.
4. `analyst` called `classify_compliance` {"statement": "The password standard requires a limit on consecutive invalid logon attempts and an automatic response.", "evidence": "The evidence shows the policy uses placeholders like '[Assignment: organization-defined number]' and '[Selection (one or more): lock the account or node for an [Assignment: organization-defined time period]]', indicating undefined requirements for specific values of attempts, time periods, and implementation options."} -> ok
   > {"label": "non_compliant", "agreement": 0.5, "votes": {"qwen3.5:4b": "needs_review", "gpt-oss:20b": "non_compliant", "qwen3-vl:4b": "abstained"}}
5. `supervisor` called `write_report` {"input": "Verdict: non_compliant. The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined the number of consecutive invalid attempts, the time period for enforcement, and the duration for automatic locking. This lack of specificity violates the requirement for concrete limits and defined automatic responses under AC-7."} -> ok
   > Password Standard Missing AC-7 Specific Requirements - Medium
6. `writer` called `draft_finding` {"statement": "The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined the number of consecutive invalid attempts, the time period for enforcement, and the duration for automatic locking. This lack of specificity violates the requirement for concrete limits and defined automatic responses under AC-7.", "label": "non_compliant", "evidence": "The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined the number of consecutive invalid attempts, the time period for enforcement, and the duration for automatic locking. This lack of specificity violates the requirement for concrete limits and defined automatic responses under AC-7."} -> ok
   > {"kind": "ticket", "title": "Password Standard Missing AC-7 Specific Requirements", "body": "The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined
7. `supervisor` called `create_ticket` {"title": "<PERSON> AC-7 Specific Requirements", "description": "The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined the number of consecutive invalid attempts, the time period for enforcement, and the duration for automatic locking. This lack of specificity violates the requirement for concrete limits and defined automatic responses under AC-7.", "severity": "medium"} -> denied
   > 

Approval `d5aa28d43f807841`: supervisor asked to run `create_ticket` with {"title": "<PERSON> AC-7 Specific Requirements", "description": "The password standard fails to define specific requirements for NIST control AC-7 (unsuccessful logon attempts). The policy relies on organizational assignments rather than fixed standards, leaving undefined the number of consecutive invalid attempts, the time period for enforcement, and the duration for automatic locking. This lack of specificity violates the requirement for concrete limits and defined automatic responses under AC-7.", "severity": "medium"} -> **denied** by demo-approver

Final status: denied (denied)

Tickets in the legacy system afterwards: []

