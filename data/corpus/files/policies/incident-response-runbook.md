# Incident Response Runbook

FICTITIOUS DOCUMENT generated for testing. Larkspur Analytics does not exist; every name, email and phone number below is invented.

## Scope

This runbook applies to every security incident that affects Larkspur Analytics systems, customer data or employee accounts. It implements NIST SP 800-53 controls IR-4 (Incident Handling) and IR-6 (Incident Reporting).

## Severity levels

- **SEV-1**: confirmed breach of customer data or ransomware on production. Page the incident commander immediately and notify the privacy office within one hour.
- **SEV-2**: suspected compromise of a single workstation or credential. Open a ticket and contain within four hours.
- **SEV-3**: policy violation without data exposure. Handle within two business days.

## On-call contacts

| Role | Name | Email | Phone |
|---|---|---|---|
| Incident commander | Marisol Quenby | marisol.quenby@larkspur.example | +1-555-0142 |
| Privacy officer | Dorian Halvorsen | dorian.halvorsen@larkspur.example | +1-555-0187 |
| Security engineering lead | Tobiah Okonkwo-Reyes | tobiah.okr@larkspur.example | +1-555-0119 |

## Steps

1. Triage: confirm the alert, assign a severity level and open an incident channel named `inc-<date>-<short-name>`.
2. Containment: isolate affected hosts from the network and disable compromised accounts. Preserve memory images before rebooting any server.
3. Eradication: remove malware, rotate every exposed secret and patch the exploited vulnerability.
4. Recovery: restore from the last clean backup and monitor the restored systems for fourteen days.
5. Lessons learned: hold a blameless postmortem within five business days and record corrective actions in the risk register.

## External reporting

Customer notification letters require approval from the privacy officer and legal counsel. Regulators must be notified within 72 hours of confirming a breach of personal data.
