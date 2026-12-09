"""DataStack の最小のアサーションテスト（本格的なテストはタスク 11.6）。"""

import aws_cdk as cdk
from aws_cdk.assertions import Match, Template

from config import get_env_config
from stacks.data_stack import DataStack


def _template(env_name: str) -> Template:
    app = cdk.App()
    stack = DataStack(app, "data", env_config=get_env_config(env_name))
    return Template.from_stack(stack)


def test_table_has_kms_ttl_gsi_and_on_demand() -> None:
    template = _template("dev")
    template.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "TableName": "message-api-dev",
            "BillingMode": "PAY_PER_REQUEST",
            "SSESpecification": {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": Match.any_value(),
            },
            "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
            "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
            "DeletionProtectionEnabled": False,
            "GlobalSecondaryIndexes": Match.array_with(
                [
                    Match.object_like({"IndexName": "GSI1"}),
                    Match.object_like({"IndexName": "GSI2"}),
                ]
            ),
        },
    )
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})


def test_prod_table_is_protected_and_retained() -> None:
    template = _template("prod")
    template.has_resource(
        "AWS::DynamoDB::Table",
        {
            "Properties": {"DeletionProtectionEnabled": True},
            "DeletionPolicy": "Retain",
        },
    )
