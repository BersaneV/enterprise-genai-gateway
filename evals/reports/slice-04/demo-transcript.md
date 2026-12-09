# Compliance review demo: human approval with a real model

Date 2026-12-09. Agents on `qwen3.5:4b` (Ollama), 3 attempts per path.

Success rate: approve path 3/3, deny path 3/3.

## Approve path

Request: Our security baseline requires locking an account after at most 3 consecutive failed logon attempts (NIST AC-7, with the organization-defined number set to 3). Check the password standard against it. If it does not meet the baseline, propose a ticket to fix it.

Tool trail:

1. `supervisor` called `research` {"input": "Find the text of NIST SP 800-53 control AC-7 (Account Management) and search for the organization's password standard regarding account lockout after failed logon attempts."} -> ok
   > **NIST SP 800-53 Control AC-7 (Unsuccessful Logon Attempts):** *   **Document ID:** `files/nist-sp800-53r5-ac-ia-controls.csv` *   **Text:** "a. Enforce a limit of [Assignment: organization-defined number] consecutive invalid logon attempts by a user during a [Assignment: organization-defined time p
2. `researcher` called `search_documents` {"query": "NIST SP 800-53 control AC-7 Account Management", "top_k": 5} -> ok
   > {   "hits": [     {       "doc_id": "files/policies/access-review-standard.pdf",       "text": "This standard implements NIST SP 800-53 AC-2 (Account Management) and AC-6 (Least Privilege). Managers must certify that every account under their responsibility is still needed and has only the access re
3. `researcher` called `query_compliance_db` {"question": "What is the organization's password standard regarding account lockout after failed logon attempts?"} -> ok
   > {   "sql": "SELECT control_text FROM security_controls WHERE family = 'Password' AND name LIKE '%account lockout%'",   "columns": [     "control_text"   ],   "rows": [] }
4. `researcher` called `search_documents` {"query": "AC-7 Account Management password standard account lockout failed logon attempts", "top_k": 5} -> ok
   > {   "hits": [     {       "doc_id": "files/nist-sp800-53r5-ac-ia-controls.csv",       "text": "identifier: AC-7; name: Unsuccessful Logon Attempts; family: Access Control; control_text: a. Enforce a limit of [Assignment: organization-defined number] consecutive invalid logon attempts by a user durin
5. `supervisor` called `analyze` {"input": "The organization's password standard (access-review-standard.pdf) references NIST AC-2 and AC-6 but does not explicitly define account lockout thresholds for failed logon attempts. The requirement is to lock an account after at most 3 consecutive failed logon attempts (NIST AC-7). Does the current standard meet this baseline?"} -> ok
   > non_compliant: The current standard does not meet the baseline because it lacks an explicit definition for account lockout thresholds, whereas NIST AC-7 requires locking an account after at most 3 consecutive failed logon attempts.
6. `analyst` called `classify_compliance` {"statement": "The organization's password standard references NIST AC-2 and AC-6 but does not explicitly define account lockout thresholds for failed logon attempts. The requirement is to lock an account after at most 3 consecutive failed logon attempts (NIST AC-7). Does the current standard meet this baseline?", "evidence": "The organization's password standard references NIST AC-2 and AC-6 but does not explicitly define account lockout thresholds for failed logon attempts. The requirement is to lock an account after at most 3 consecutive failed logon attempts (NIST AC-7). Does the current standard meet this baseline?"} -> ok
   > {"label": "non_compliant", "agreement": 0.67, "votes": {"qwen3.5:4b": "needs_review", "gpt-oss:20b": "non_compliant", "granite4:3b": "non_compliant"}}
7. `supervisor` called `write_report` {"input": "Verdict: non_compliant. The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts."} -> ok
   > Missing Account Lockout Threshold in Password Standard - medium
8. `writer` called `draft_finding` {"statement": "The organization's password standard does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts.", "label": "non_compliant", "evidence": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts."} -> ok
   > {"kind": "ticket", "title": "Missing Account Lockout Threshold in Password Standard", "body": "The organization's password standard fails to explicitly define the account lockout threshold for failed logon attempts, violating NIST SP 800-53 control AC-7 which requires this definition. The baseline m
9. `supervisor` called `create_ticket` {"title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium"} -> ok
   > {   "id": "LEG-0001",   "title": "Missing Account Lockout Threshold in Password Standard",   "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 contr

Approval `7dff6a17eb84c7c6`: supervisor asked to run `create_ticket` with {"title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium"} -> **approved** by demo-approver

Final status: completed (end_turn)

Agent answer:

> **Summary:**
The organization's password standard was found to be **non-compliant** with NIST SP 800-53 control AC-7. The standard does not explicitly define the account lockout threshold for failed logon attempts, which is required by the baseline (at most 3 consecutive failures). A ticket (LEG-0001) with medium severity has been created to address this gap.

Tickets in the legacy system afterwards: [{"id": "LEG-0001", "title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium", "status": "open"}]

## Deny path

Request: Our security baseline requires locking an account after at most 3 consecutive failed logon attempts (NIST AC-7, with the organization-defined number set to 3). Check the password standard against it. If it does not meet the baseline, propose a ticket to fix it.

Tool trail:

1. `supervisor` called `research` {"input": "Find the text of NIST SP 800-53 control AC-7 (Account Management) and search for the organization's password standard regarding account lockout after failed logon attempts."} -> ok
   > **NIST SP 800-53 Control AC-7 (Unsuccessful Logon Attempts):** *   **Source:** `files/nist-sp800-53r5-ac-ia-controls.csv` and `wiki/AC-7.md` *   **Text:** "a. Enforce a limit of [Assignment: organization-defined number] consecutive invalid logon attempts by a user during a [Assignment: organization-
2. `researcher` called `search_documents` {"query": "NIST SP 800-53 control AC-7 Account Management", "top_k": 5} -> ok
   > {   "hits": [     {       "doc_id": "files/policies/access-review-standard.pdf",       "text": "This standard implements NIST SP 800-53 AC-2 (Account Management) and AC-6 (Least Privilege). Managers must certify that every account under their responsibility is still needed and has only the access re
3. `researcher` called `query_compliance_db` {"question": "What is the organization's password standard regarding account lockout after failed logon attempts?"} -> ok
   > {   "sql": "SELECT control_text FROM security_controls WHERE family = 'Password' AND name LIKE '%account lockout%'",   "columns": [     "control_text"   ],   "rows": [] }
4. `researcher` called `search_documents` {"query": "AC-7 Account Management password standard account lockout failed logon attempts", "top_k": 5} -> ok
   > {   "hits": [     {       "doc_id": "files/nist-sp800-53r5-ac-ia-controls.csv",       "text": "identifier: AC-7; name: Unsuccessful Logon Attempts; family: Access Control; control_text: a. Enforce a limit of [Assignment: organization-defined number] consecutive invalid logon attempts by a user durin
5. `supervisor` called `analyze` {"input": "The organization's password standard states \"Managers must certify that every account under their responsibility is still needed and has only the access required for the job.\" This implements AC-2, not a specific lockout policy. The NIST control AC-7 requires enforcing a limit of [organization-defined number] consecutive invalid logon attempts and automatically locking the account. Does the organization's password standard meet the baseline requirement of locking an account after at most 3 consecutive failed logon attempts?"} -> ok
   > non_compliant: The provided evidence explicitly states that the organization's password standard implements AC-2 (access certification) rather than a specific lockout policy, and it does not mention any requirement to lock accounts after failed logon attempts.
6. `analyst` called `classify_compliance` {"statement": "The organization's password standard meets the baseline requirement of locking an account after at most 3 consecutive failed logon attempts.", "evidence": "The organization's password standard states \"Managers must certify that every account under their responsibility is still needed and has only the access required for the job.\" This implements AC-2, not a specific lockout policy. The NIST control AC-7 requires enforcing a limit of [organization-defined number] consecutive invalid logon attempts and automatically locking the account."} -> ok
   > {"label": "non_compliant", "agreement": 1.0, "votes": {"qwen3.5:4b": "non_compliant", "gpt-oss:20b": "non_compliant", "granite4:3b": "non_compliant"}}
7. `supervisor` called `write_report` {"input": "Verdict: non_compliant. The organization's password standard (AC-2) does not address the NIST AC-7 control for account lockout after failed logon attempts. The baseline requires locking an account after at most 3 consecutive failed logon attempts, but the current policy only mandates access certification without specifying a lockout threshold or time period."} -> ok
   > Missing NIST AC-7 Lockout Requirements - medium
8. `writer` called `draft_finding` {"statement": "The organization's password standard (AC-2) does not address the NIST AC-7 control for account lockout after failed logon attempts. The baseline requires locking an account after at most 3 consecutive failed logon attempts, but the current policy only mandates access certification without specifying a lockout threshold or time period.", "label": "non_compliant", "evidence": "The baseline requires locking an account after at most 3 consecutive failed logon attempts, but the current policy only mandates access certification without specifying a lockout threshold or time period."} -> ok
   > {"kind": "ticket", "title": "Missing NIST AC-7 Lockout Requirements", "body": "The organization's password standard (AC-2) does not address the NIST AC-7 control for account lockout after failed logon attempts. The baseline requires locking an account after at most 3 consecutive failed logon attempt
9. `supervisor` called `create_ticket` {"title": "NIST AC-7 Lockout Policy Implementation Required", "description": "The organization's password standard does not meet the baseline requirement of locking an account after at most 3 consecutive failed logon attempts (NIST AC-7). The current policy only addresses access certification (AC-2) and lacks a specific lockout threshold or time period. A new policy must be drafted to enforce the required limit of 3 consecutive invalid logon attempts and automatic account lockout.", "severity": "medium"} -> denied
   > 

Approval `a7c3812ab4cac3d6`: supervisor asked to run `create_ticket` with {"title": "NIST AC-7 Lockout Policy Implementation Required", "description": "The organization's password standard does not meet the baseline requirement of locking an account after at most 3 consecutive failed logon attempts (NIST AC-7). The current policy only addresses access certification (AC-2) and lacks a specific lockout threshold or time period. A new policy must be drafted to enforce the required limit of 3 consecutive invalid logon attempts and automatic account lockout.", "severity": "medium"} -> **denied** by demo-approver

Final status: denied (denied)

Tickets in the legacy system afterwards: [{"id": "LEG-0001", "title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium", "status": "open"}]

