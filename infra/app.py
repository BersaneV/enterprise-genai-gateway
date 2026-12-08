"""CDK entry point. cdk-nag (AWS Solutions rules) validates every synth; any error fails it."""

import aws_cdk as cdk
from cdk_nag import AwsSolutionsChecks

from stacks.foundation import FoundationStack

app = cdk.App()
FoundationStack(app, "GenAiGateway-Foundation")
cdk.Validations.of(app).add_plugins(AwsSolutionsChecks(app, verbose=True))
app.synth()
