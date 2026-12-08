"""cdk-nag must pass on the real stacks and must bite on a known-bad resource."""

import aws_cdk as cdk
import pytest
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Template
from cdk_nag import AwsSolutionsChecks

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
