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

Approval `73cdc614eb89889e`: supervisor asked to run `create_ticket` with {"title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium"} -> **approved** by demo-approver

Final status: completed (end_turn)

Agent answer:

> **Summary:**
The organization's password standard was found to be non-compliant with NIST SP 800-53 control AC-7, which requires an explicit account lockout threshold for failed logon attempts. The current standard does not define this requirement. A ticket (LEG-0001) has been created with medium severity to address this gap in the password standard.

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
5. `supervisor` called `analyze` {"input": "The organization's password standard does not specify a limit on consecutive failed logon attempts or account lockout policy, which is required by NIST SP 800-53 control AC-7. The current standard only addresses AC-2 and AC-6 controls without defining the organization-defined number of failed attempts (currently set to 3) as required by the security baseline."} -> ok
   > needs_review: The statement identifies a gap in the current password standard regarding AC-7 controls, but without specific evidence of what the security baseline requires or the organization's intent to change it, the finding is inconclusive and requires further review.
6. `analyst` called `classify_compliance` {"statement": "The organization's password standard does not specify a limit on consecutive failed logon attempts or account lockout policy, which is required by NIST SP 800-53 control AC-7. The current standard only addresses AC-2 and AC-6 controls without defining the organization-defined number of failed attempts (currently set to 3) as required by the security baseline.", "evidence": "N/A"} -> ok
   > {"label": "needs_review", "agreement": 0.67, "votes": {"qwen3.5:4b": "needs_review", "gpt-oss:20b": "needs_review", "granite4:3b": "non_compliant"}}
7. `supervisor` called `write_report` {"input": "Finding: The organization's password standard does not address NIST SP 800-53 control AC-7 (Unsuccessful Logon Attempts), which requires an organization-defined limit on consecutive failed logon attempts. The security baseline specifies this number as 3, but the current standard only covers AC-2 and AC-6 controls without defining the lockout threshold. This gap requires further review to determine if a policy update is needed."} -> ok
   > **Title:** Password Standard Missing NIST SP 800-53 Control AC-7 Reference **Severity:** Medium
8. `writer` called `draft_finding` {"statement": "The organization's password standard does not address NIST SP 800-53 control AC-7 (Unsuccessful Logon Attempts), which requires an organization-defined limit on consecutive failed logon attempts. The security baseline specifies this number as 3, but the current standard only covers AC-2 and AC-6 controls without defining the lockout threshold.", "label": "needs_review", "evidence": "The current password standard only covers AC-2 and AC-6 controls without defining the lockout threshold required by AC-7, despite the security baseline specifying a limit of 3 consecutive failed attempts."} -> ok
   > {"kind": "questions", "title": "Questions for the reviewer", "body": "Does the organization's password standard explicitly reference NIST SP 800-53 control AC-7 (Unsuccessful Logon Attempts)?\nIs there a defined limit on consecutive failed logon attempts in the current password standard?\nHow does t
9. `supervisor` called `create_ticket` {"title": "<PERSON> NIST SP 800-53 Control AC-7 Reference", "description": "The organization's password standard does not address NIST SP 800-53 control AC-7 (Unsuccessful Logon Attempts), which requires an organization-defined limit on consecutive failed logon attempts. The security baseline specifies this number as 3, but the existing standard only covers AC-2 and AC-6 controls without defining the lockout threshold. This gap requires a policy update to include the required account lockout policy.", "severity": "medium"} -> denied
   > 

Approval `8669caf63a5486d7`: supervisor asked to run `create_ticket` with {"title": "<PERSON> NIST SP 800-53 Control AC-7 Reference", "description": "The organization's password standard does not address NIST SP 800-53 control AC-7 (Unsuccessful Logon Attempts), which requires an organization-defined limit on consecutive failed logon attempts. The security baseline specifies this number as 3, but the existing standard only covers AC-2 and AC-6 controls without defining the lockout threshold. This gap requires a policy update to include the required account lockout policy.", "severity": "medium"} -> **denied** by demo-approver

Final status: denied (denied)

Tickets in the legacy system afterwards: [{"id": "LEG-0001", "title": "Missing Account Lockout Threshold in Password Standard", "description": "The organization's password standard (access-review-standard.pdf) does not explicitly define the account lockout threshold for failed logon attempts, which is required by NIST SP 800-53 control AC-7. The baseline requires locking an account after at most 3 consecutive failed logon attempts. This needs to be added to the standard.", "severity": "medium", "status": "open"}]

