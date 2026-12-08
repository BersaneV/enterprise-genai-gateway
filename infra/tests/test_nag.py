"""cdk-nag must pass on the real stacks and must bite on a known-bad resource."""

import functools
import runpy
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template
from cdk_nag import AwsSolutionsChecks
from constructs import Construct

from stacks import foundation
from stacks.foundation import FoundationStack


def _synth_with_nag(app: cdk.App) -> None:
    cdk.Validations.of(app).add_plugins(AwsSolutionsChecks(app))
    app.synth()


def test_foundation_stack_passes_nag() -> None:
    app = cdk.App()
    FoundationStack(app, "Foundation")
    _synth_with_nag(app)


def test_foundation_key_rotates() -> None:
    stack = FoundationStack(cdk.App(), "Foundation")
    Template.from_stack(stack).has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})


def test_nag_rejects_an_insecure_bucket() -> None:
    app = cdk.App()
    s3.Bucket(cdk.Stack(app, "Insecure"), "Open")  # no SSL enforcement, no access logs
    with pytest.raises(RuntimeError, match="AwsSolutions-S10"):
        _synth_with_nag(app)


APP = Path(__file__).resolve().parents[1] / "app.py"


def _run_real_app(monkeypatch: pytest.MonkeyPatch, outdir: Path) -> None:
    # The jsii runtime is shared across tests, so redirect the output via App(outdir=...).
    monkeypatch.setattr(cdk, "App", functools.partial(cdk.App, outdir=str(outdir)))
    runpy.run_path(str(APP), run_name="__main__")


def test_real_app_synthesizes_clean(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _run_real_app(monkeypatch, tmp_path)
    assert (tmp_path / "GenAiGateway-Foundation.template.json").is_file()


def test_real_app_has_nag_wired(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class InsecureFoundation(foundation.FoundationStack):
        def __init__(self, scope: Construct, construct_id: str) -> None:
            super().__init__(scope, construct_id)
            s3.Bucket(self, "Open")  # violates AwsSolutions-S10 unless nag is off

    monkeypatch.setattr(foundation, "FoundationStack", InsecureFoundation)
    with pytest.raises(RuntimeError, match="AwsSolutions-S10"):
        _run_real_app(monkeypatch, tmp_path)
