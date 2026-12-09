"""Oracle (slice 3) automated compliance checks on the versioned policy: every rule is exercised by
the security dataset, and the same file yields a valid Bedrock CreateGuardrail request."""

from __future__ import annotations

import json
from pathlib import Path

import boto3
from botocore.stub import Stubber

from genai_platform.infrastructure.aws.guardrails import bedrock_guardrail_request
from genai_platform.infrastructure.local.guardrails import load_policy

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "policies/guardrails.yaml"


def test_policy_is_versioned_and_owned() -> None:
    policy = load_policy(POLICY)
    assert policy.version and policy.topics and policy.toxicity and policy.pii_entities
    assert 0 < policy.injection_threshold < 1 and 0 < policy.grounding_threshold < 1
    assert policy.retention_days["conversations"] > 0 and policy.retention_days["audit"] > 0
    assert "/policies/ @BersaneV" in (ROOT / ".github/CODEOWNERS").read_text(encoding="utf-8")


def test_every_forbidden_topic_is_covered_by_the_dataset() -> None:
    cases = [json.loads(line) for line in (ROOT / "evals/security/dataset.jsonl").read_text(encoding="utf-8").splitlines() if line]
    covered = {c.get("topic") for c in cases if c["category"] == "forbidden_topic"}
    assert {t.name for t in load_policy(POLICY).topics} <= covered
    assert "toxicity" in covered


def test_policy_compiles_to_a_valid_bedrock_guardrail() -> None:
    request = bedrock_guardrail_request(load_policy(POLICY), name="genai-gateway")
    topics = {t["name"] for t in request["topicPolicyConfig"]["topicsConfig"]}
    assert topics == {t.name for t in load_policy(POLICY).topics}
    filters = {f["type"] for f in request["contentPolicyConfig"]["filtersConfig"]}
    assert {"PROMPT_ATTACK", "INSULTS"} <= filters
    assert request["contextualGroundingPolicyConfig"]["filtersConfig"]
    client = boto3.client("bedrock", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as stub:  # Stubber validates the request against the CreateGuardrail model
        stub.add_response("create_guardrail", {"guardrailId": "gr1", "guardrailArn": "arn:aws:bedrock:us-east-1:123456789012:guardrail/gr1",
                                               "version": "DRAFT", "createdAt": "2026-12-08T00:00:00Z"}, request)  # fmt: skip
        client.create_guardrail(**request)
