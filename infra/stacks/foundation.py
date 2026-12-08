"""Foundation stack: the customer-managed KMS key every data store in later stacks encrypts with."""

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from constructs import Construct


class FoundationStack(Stack):
    def __init__(self, scope: Construct, construct_id: str) -> None:
        super().__init__(scope, construct_id)
        self.data_key = kms.Key(
            self,
            "DataKey",
            alias="alias/genai-gateway/data",
            description="Encrypts documents, vectors, logs and conversation history.",
            enable_key_rotation=True,
            # Demo stacks are destroyed after recording; keep the minimum pending window.
            pending_window=Duration.days(7),
            removal_policy=RemovalPolicy.DESTROY,
        )
