"""設定と秘密情報のスタック（KMS、Secrets Manager、SSM Parameter Store）。

Lambda への読み取り権限の付与は Lambda を定義するスタック（タスク 11.2）が行う。
ここでは、そのスタックが参照できるよう、キー・シークレット・パラメータを属性として公開する。
"""

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_ssm as ssm
from constructs import Construct

import settings_data
from config import EnvConfig


class ConfigStack(Stack):
    """秘密情報と設定データを持つスタック。環境差は EnvConfig だけにする（要件 24.2）。"""

    def __init__(self, scope: Construct, construct_id: str, *, env_config: EnvConfig, **kwargs):
        super().__init__(scope, construct_id, **kwargs)

        env = env_config.name
        removal_policy = RemovalPolicy.RETAIN if env_config.protect_data else RemovalPolicy.DESTROY

        # Secrets Manager と SSM の SecureString に使うカスタマーマネージドキー。
        # DynamoDB 用のキーは DataStack にあり、別にしている。
        self.key = kms.Key(
            self,
            "SecretsKey",
            alias=f"alias/message-api-{env}-secrets",
            enable_key_rotation=True,
            removal_policy=removal_policy,
        )

        # API_Client の認証情報の元データを保持するシークレットの枠。
        # 値はコードにも設定値にも書かない（要件 24.3）。デプロイ後に運用者が設定する。
        # 作成時の初期値は Secrets Manager が自動生成するプレースホルダーで、実値ではない。
        self.client_credentials_secret = secretsmanager.Secret(
            self,
            "ClientCredentialsSecret",
            secret_name=f"message-api/{env}/client-credentials",
            description="API_Client の認証情報の元データ。値はデプロイ後に運用者が設定する。",
            encryption_key=self.key,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                secret_string_template="{}",
                generate_string_key="placeholder",
            ),
            removal_policy=removal_policy,
        )

        # コールバックの署名用シークレット。次版（要件 18）のために枠だけ予約し、初版では使わない。
        self.callback_signing_secret = secretsmanager.Secret(
            self,
            "CallbackSigningSecret",
            secret_name=f"message-api/{env}/callback-signing",
            description="コールバック署名用シークレット（次版で使う予約枠。初版では使わない）。",
            encryption_key=self.key,
            generate_secret_string=secretsmanager.SecretStringGenerator(
                password_length=64,
                exclude_punctuation=True,
            ),
            removal_policy=removal_policy,
        )

        # 生成モデルの識別子（要件 24.4）。値は環境ごとの設定値から入る。
        self.model_id_parameter = ssm.StringParameter(
            self,
            "ModelIdParameter",
            parameter_name=f"/message-api/{env}/model/id",
            string_value=env_config.model_id,
            description="生成モデルの識別子",
        )

        # Platform_Profile の定義（要件 7.11）。
        self.platforms_parameter = ssm.StringParameter(
            self,
            "PlatformsParameter",
            parameter_name=f"/message-api/{env}/platforms",
            string_value=settings_data.platforms_json(),
            description="Platform と Platform_Profile の定義（JSON）",
        )

        # Style_Preset の定義（要件 20.4）。
        self.style_presets_parameter = ssm.StringParameter(
            self,
            "StylePresetsParameter",
            parameter_name=f"/message-api/{env}/style-presets",
            string_value=settings_data.style_presets_json(),
            description="Style_Preset の定義（JSON）",
        )
