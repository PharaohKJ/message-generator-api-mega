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

        # 単一テーブル設計（design「DynamoDB の単一テーブル」）。キー設計の要点:
        #   PK = CLIENT#<client_id>#OWNER#<owner_id>（Owner の項目はすべて同じ PK に置く）。
        #   SK = PROJECT#<pid>（Project の根）、PD#<pid>#...（その Project 配下の Event、Info、
        #        Document、Generation_Job、Candidate）、TAGP#/TAGE#（Tag の索引）。
        #   API_Client の設定（CLIENT#<id> / PROFILE）、日次カウンタ（QUOTA#）、
        #   冪等性の記録（CLIENT#<id>#IDEM#<key> / IDEM）は別の PK に置く。
        # 旧版のキー（SK が JOB# または CAND# で始まる項目）は読まない。
        # デプロイの前に cdk/scripts/purge_legacy_items.py で消す。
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

        # GSI1: Job_ID / Candidate_ID による取得（GSI1PK = JOB#<id> または CAND#<id>）。
        # SK に作成日時が入っているので、ID だけでは SK を作れない。
        # 取得後に PK と project_id を確かめる。
        self.table.add_global_secondary_index(
            index_name=self.GSI1_NAME,
            partition_key=dynamodb.Attribute(name="GSI1PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="GSI1SK", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )
        # GSI2: 重複を避けるための比較対象の取得（GSI2PK = <opk>#P#<pid>#E#<eid または ->、
        # GSI2SK = <created_at>#<cand_id>。Candidate だけが持つ）。
        self.table.add_global_secondary_index(
            index_name=self.GSI2_NAME,
            partition_key=dynamodb.Attribute(name="GSI2PK", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="GSI2SK", type=dynamodb.AttributeType.STRING),
            projection_type=dynamodb.ProjectionType.ALL,
        )

    GSI1_NAME = "GSI1"
    GSI2_NAME = "GSI2"
