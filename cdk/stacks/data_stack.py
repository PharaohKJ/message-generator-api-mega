"""データストアのスタック（DynamoDB 単一テーブルと KMS キー）。"""

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_kms as kms
from constructs import Construct

from config import EnvConfig


class DataStack(Stack):
    """DynamoDB の単一テーブルを持つスタック。

    DynamoDB はリージョン内で複数 AZ にまたがるマネージドサービスであり、
    1 AZ の停止でもテーブルは利用できる（要件 24.5）。
    """

    def __init__(self, scope: Construct, construct_id: str, *, env_config: EnvConfig, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        removal_policy = RemovalPolicy.RETAIN if env_config.protect_data else RemovalPolicy.DESTROY

        # テーブルの暗号化に使うカスタマーマネージドキー（要件 21.2）。ローテーションを有効にする。
        self.key = kms.Key(
            self,
            "TableKey",
            alias=f"alias/message-api-{env_config.name}-table",
            enable_key_rotation=True,
            removal_policy=removal_policy,
        )

        # 単一テーブル設計（design「DynamoDB の単一テーブル設計」）。
        self.table = dynamodb.Table(
            self,
            "Table",
            table_name=f"message-api-{env_config.name}",
            partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.CUSTOMER_MANAGED,
            encryption_key=self.key,
            time_to_live_attribute="ttl",
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            deletion_protection=env_config.protect_data,
            removal_policy=removal_policy,
        )

        # GSI1: Job_ID / Candidate_ID による取得（Owner を知らない取得）。
        self.table.add_global_secondary_index(
            index_name=self.GSI1_NAME,
            partition_key=dynamodb.Attribute(name="GSI1PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="GSI1SK", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        # GSI2: Event_Ref での比較対象の取得（要件 11）。
        self.table.add_global_secondary_index(
            index_name=self.GSI2_NAME,
            partition_key=dynamodb.Attribute(name="GSI2PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="GSI2SK", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )

    GSI1_NAME = "GSI1"
    GSI2_NAME = "GSI2"
