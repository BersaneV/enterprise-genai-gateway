"""PromptRegistry contract: versioned YAML and Bedrock Prompt Management (Stubber) serve the newest
approved/published version, honour a pinned version, never serve drafts, render the variables."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from genai_platform.application.ports import PromptRegistry
from genai_platform.infrastructure.aws.bedrock import BedrockPromptRegistry
from genai_platform.infrastructure.local.prompts import YamlPromptRegistry

SYSTEM = "You answer from sources."
YAML = """
name: rag-answer
versions:
  - {version: 1.0.0, status: approved, approved_by: "@owner", variables: [context, question],
     system: "old", template: "old {context} {question}"}
  - {version: 1.1.0, status: approved, approved_by: "@owner", variables: [context, question],
     system: "You answer from sources.", template: "Sources: {context} JSON {{\\"k\\": 1}} Q: {question}"}
  - {version: 2.0.0, status: draft, variables: [context, question],
     system: "unreviewed", template: "draft {context} {question}"}
"""


def _bedrock_prompt(version: str, system: str, text: str) -> dict[str, object]:
    return {
        "name": "rag-answer", "id": "PROMPT12345", "arn": "arn:aws:bedrock:us-east-1:123456789012:prompt/PROMPT12345",
        "version": version, "defaultVariant": "v", "createdAt": "2026-12-08T00:00:00Z",
        "updatedAt": "2026-12-08T00:00:00Z",
        "variants": [{"name": "v", "templateType": "CHAT", "templateConfiguration": {"chat": {
            "system": [{"text": system}],
            "messages": [{"role": "user", "content": [{"text": text}]}],
            "inputVariables": [{"name": "context"}, {"name": "question"}]}}}],
    }  # fmt: skip


@pytest.fixture(params=["yaml", "bedrock"])
def registry(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[PromptRegistry, str, str]]:
    if request.param == "yaml":
        (tmp_path / "rag-answer.yaml").write_text(YAML, encoding="utf-8")
        yield YamlPromptRegistry(tmp_path), "1.1.0", "1.0.0"
        return
    client = boto3.client("bedrock-agent", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    summary = {"name": "rag-answer", "id": "PROMPT12345", "arn": "arn:aws:bedrock:us-east-1:123456789012:prompt/PROMPT12345",
               "createdAt": "2026-12-08T00:00:00Z", "updatedAt": "2026-12-08T00:00:00Z"}  # fmt: skip
    with Stubber(client) as stub:
        stub.add_response("list_prompts", {"promptSummaries": [{**summary, "version": v} for v in ["DRAFT", "1", "2"]]},
                          {"promptIdentifier": "PROMPT12345"})  # fmt: skip
        stub.add_response("get_prompt", _bedrock_prompt("2", SYSTEM, 'Sources: {{context}} JSON {"k": 1} Q: {{question}}'),
                          {"promptIdentifier": "PROMPT12345", "promptVersion": "2"})  # fmt: skip
        stub.add_response("get_prompt", _bedrock_prompt("1", "old", "old {{context}} {{question}}"),
                          {"promptIdentifier": "PROMPT12345", "promptVersion": "1"})  # fmt: skip
        yield BedrockPromptRegistry(client, {"rag-answer": "PROMPT12345"}), "2", "1"


def test_newest_approved_version_renders(registry: tuple[PromptRegistry, str, str]) -> None:
    prompts, latest, pinned = registry
    template = prompts.get("rag-answer")
    assert template.version == latest and template.ref == f"rag-answer@{latest}"
    assert template.system == SYSTEM
    assert set(template.variables) == {"context", "question"}
    assert template.render(context="[1] a", question="q?") == 'Sources: [1] a JSON {"k": 1} Q: q?'
    with pytest.raises(KeyError):
        template.render(context="only one")
    old = prompts.get("rag-answer", version=pinned)
    assert old.version == pinned and old.render(context="c", question="q") == "old c q"


def test_unknown_prompt_is_a_key_error(registry: tuple[PromptRegistry, str, str]) -> None:
    with pytest.raises(KeyError):
        registry[0].get("does-not-exist")


def test_yaml_never_serves_drafts_or_escapes_its_directory(tmp_path: Path) -> None:
    (tmp_path / "rag-answer.yaml").write_text(YAML, encoding="utf-8")
    prompts = YamlPromptRegistry(tmp_path)
    with pytest.raises(KeyError):
        prompts.get("rag-answer", version="2.0.0")
    with pytest.raises(KeyError):
        prompts.get("../rag-answer")


def test_repository_prompts_are_approved_and_owned() -> None:
    root = Path(__file__).resolve().parents[2]
    prompts = YamlPromptRegistry(root / "prompts")
    for name, variables in {"rag-answer": {"context", "question"}, "query-planner": {"history", "question"}}.items():
        template = prompts.get(name)
        assert template.approved_by and set(template.variables) == variables
        template.render(**dict.fromkeys(variables, "x"))
    assert "/prompts/ @BersaneV" in (root / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
