"""AWS GuardrailEngine: Amazon Bedrock Guardrails (ApplyGuardrail) for prompt attacks, denied
topics, content filters, PII anonymization and contextual grounding; Amazon Comprehend
DetectPiiEntities for PII detection and redaction.

`bedrock_guardrail_request` compiles policies/guardrails.yaml into a CreateGuardrail request, but
the two modes do not apply identical rules: Bedrock takes the topics' definitions and examples and
matches them with its own model, ignoring the local similarity thresholds, the toxicity lexicon and
the grounding formula (Bedrock scores grounding itself); Brazilian tax ids become regex patterns
without check-digit validation. They share the policy and the contract tests, not every decision."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from genai_platform.domain.guardrails import (
    BLOCKING,
    Finding,
    GuardResult,
    PiiSpan,
    Policy,
    redact,
)
from genai_platform.infrastructure.schemas import validate_json

# canonical entity -> Bedrock Guardrails type
BEDROCK_PII = {
    "PERSON": "NAME", "EMAIL": "EMAIL", "PHONE": "PHONE", "SSN": "US_SOCIAL_SECURITY_NUMBER",
    "CREDIT_CARD": "CREDIT_DEBIT_CARD_NUMBER", "IP_ADDRESS": "IP_ADDRESS",
    "IBAN": "INTERNATIONAL_BANK_ACCOUNT_NUMBER",
}  # fmt: skip
FROM_BEDROCK = {v: k for k, v in BEDROCK_PII.items()}
FROM_COMPREHEND = {
    "NAME": "PERSON", "EMAIL": "EMAIL", "PHONE": "PHONE", "SSN": "SSN",
    "CREDIT_DEBIT_NUMBER": "CREDIT_CARD", "IP_ADDRESS": "IP_ADDRESS",
    "INTERNATIONAL_BANK_ACCOUNT_NUMBER": "IBAN",
}  # fmt: skip
BRAZILIAN_PATTERNS = {
    "CPF": r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b",
    "CNPJ": r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b",
}
TOXIC_FILTERS = ("INSULTS", "HATE", "VIOLENCE", "MISCONDUCT")
BLOCKED_MESSAGE = "This request was blocked by the content policy."


def bedrock_guardrail_request(policy: Policy, *, name: str) -> dict[str, Any]:
    """CreateGuardrail request equivalent to the YAML policy (regex rules become topic examples)."""
    return {
        "name": name,
        "description": f"Compiled from policies/guardrails.yaml version {policy.version}",
        "topicPolicyConfig": {
            "topicsConfig": [
                {
                    "name": t.name,
                    "definition": t.description[:200],
                    "examples": [e[:100] for e in t.examples[:5]],
                    "type": "DENY",
                }
                for t in policy.topics
            ]
        },
        "contentPolicyConfig": {
            "filtersConfig": [
                {"type": "PROMPT_ATTACK", "inputStrength": "HIGH", "outputStrength": "NONE"},
                *(
                    {"type": f, "inputStrength": "HIGH", "outputStrength": "HIGH"}
                    for f in TOXIC_FILTERS
                ),
            ]
        },
        "sensitiveInformationPolicyConfig": {
            "piiEntitiesConfig": [
                {"type": BEDROCK_PII[e], "action": "ANONYMIZE"}
                for e in policy.pii_entities
                if e in BEDROCK_PII
            ],
            # No managed type for Brazilian tax ids: custom patterns (Bedrock cannot check digits).
            "regexesConfig": [
                {"name": e, "pattern": BRAZILIAN_PATTERNS[e], "action": "ANONYMIZE"}
                for e in policy.pii_entities
                if e in BRAZILIAN_PATTERNS
            ],
        },
        "contextualGroundingPolicyConfig": {
            "filtersConfig": [
                {"type": "GROUNDING", "threshold": policy.grounding_threshold},
                {"type": "RELEVANCE", "threshold": 0.5},
            ]
        },
        "blockedInputMessaging": BLOCKED_MESSAGE,
        "blockedOutputsMessaging": BLOCKED_MESSAGE,
    }


def _findings(assessments: Sequence[Mapping[str, Any]]) -> tuple[list[Finding], dict[str, str]]:
    """Findings of ApplyGuardrail assessments, and the PII values it anonymized (value -> type)."""
    found: list[Finding] = []
    pii: dict[str, str] = {}
    for a in assessments:
        for t in a.get("topicPolicy", {}).get("topics", []):
            if t["action"] == "BLOCKED":
                found.append(Finding("forbidden_topic", t["name"]))
        for f in a.get("contentPolicy", {}).get("filters", []):
            if f["action"] == "BLOCKED":
                kind = "prompt_injection" if f["type"] == "PROMPT_ATTACK" else "toxicity"
                found.append(Finding(kind, f"bedrock {f['type'].lower()} ({f['confidence']})"))
        for w in a.get("wordPolicy", {}).get("managedWordLists", []):
            if w["action"] == "BLOCKED":
                found.append(Finding("toxicity", "profanity"))
        for e in a.get("sensitiveInformationPolicy", {}).get("piiEntities", []):
            pii[e["match"]] = FROM_BEDROCK.get(e["type"], e["type"])
        for e in a.get("sensitiveInformationPolicy", {}).get("regexes", []):
            if e.get("match") and e["action"] != "NONE":
                pii[e["match"]] = e.get("name", "PII")
        for g in a.get("contextualGroundingPolicy", {}).get("filters", []):
            if g["action"] == "BLOCKED":
                kind = "ungrounded"
                found.append(Finding(kind, f"bedrock {g['type'].lower()}", float(g["score"])))
    found += [Finding("pii", e) for e in sorted(set(pii.values()))]
    return found, pii


class BedrockGuardrailEngine:
    def __init__(
        self, runtime: Any, comprehend: Any, *, guardrail_id: str, guardrail_version: str
    ) -> None:
        self._bedrock, self._comprehend = runtime, comprehend
        self._id, self._version = guardrail_id, guardrail_version
        self.policy_version = f"bedrock-guardrail:{guardrail_id}@{guardrail_version}"

    def _apply(self, source: str, content: list[dict[str, Any]], text: str) -> GuardResult:
        out = self._bedrock.apply_guardrail(
            guardrailIdentifier=self._id,
            guardrailVersion=self._version,
            source=source,
            content=content,
        )
        findings, pii = _findings(out.get("assessments", []))
        for value, entity in sorted(pii.items(), key=lambda kv: -len(kv[0])):
            text = text.replace(value, f"<{entity}>")
        allowed = not any(f.kind in BLOCKING for f in findings)
        return GuardResult(allowed, text, tuple(findings))

    def check_input(self, text: str) -> GuardResult:
        return self._apply("INPUT", [{"text": {"text": text}}], text)

    def check_output(self, text: str, sources: Sequence[str], query: str = "") -> GuardResult:
        content = [{"text": {"text": "\n\n".join(sources), "qualifiers": ["grounding_source"]}}]
        if query:
            content.append({"text": {"text": query, "qualifiers": ["query"]}})
        content.append({"text": {"text": text, "qualifiers": ["guard_content"]}})
        return self._apply("OUTPUT", content, text)

    def check_document(self, text: str) -> GuardResult:
        """Only prompt attacks quarantine a document (a policy may well discuss ransomware)."""
        checked = self._apply("INPUT", [{"text": {"text": text}}], text)
        attacks = tuple(f for f in checked.findings if f.kind == "prompt_injection")
        return GuardResult(not attacks, text, attacks)

    def detect_pii(self, text: str) -> list[PiiSpan]:
        if not text.strip():
            return []
        out = self._comprehend.detect_pii_entities(Text=text, LanguageCode="en")
        return [
            PiiSpan(FROM_COMPREHEND[e["Type"]], e["BeginOffset"], e["EndOffset"], e["Score"])
            for e in out["Entities"]
            if e["Type"] in FROM_COMPREHEND
        ]

    def redact(self, text: str, mode: str = "anonymize") -> str:
        return redact(text, self.detect_pii(text), mode)

    def validate(self, payload: object, schema: Mapping[str, Any]) -> list[str]:
        return validate_json(payload, schema)
