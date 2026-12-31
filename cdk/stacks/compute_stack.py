"""計算とゲートウェイのスタック（Lambda 3 つ、API Gateway のリージョン REST API）。

- Lambda は API ハンドラ、オーソライザー、削除ワーカー、停滞 Job の回収ワーカーの 4 つ。
- API Gateway はリージョンエンドポイントの REST API。/health 以外にオーソライザーを付ける。
- 複数 AZ での稼働（要件 24.5）: Lambda、API Gateway、DynamoDB、SSM、Secrets Manager は
  マネージドで複数 AZ にまたがる。Lambda を VPC に入れない（VPC・サブネット・NAT を作らない）
  ので、1 つの AZ が停止しても、残りの AZ で受け付けと処理を続けられる（design の
  「生成モデル」の行と同じ考え方）。
  環境ごとの差は EnvConfig だけで、このスタックの定義は環境によって分岐しない（要件 24.2）。
- ゲートウェイレスポンス（401、403、429、400、413 などの共通エラー形式）は
  ``stacks/gateway_responses.py`` で定義する（タスク 6.2）。Usage Plan は
  ``_define_usage_plan``、API_Client ごとの Usage Plan は
  ``stacks/api_client_usage_plan.py``（タスク 8.3）。
"""

from pathlib import Path

from aws_cdk import Duration, Stack
from aws_cdk import aws_apigateway as apigw
from aws_cdk import aws_certificatemanager as acm
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from config import EnvConfig
from observability_constants import metrics_namespace
from stacks.api_client_usage_plan import ApiClientUsagePlan
from stacks.config_stack import ConfigStack
from stacks.data_stack import DataStack
from stacks.gateway_responses import add_gateway_responses
from stacks.observability_stack import (
    STALE_JOB_REAPER_SCHEDULE_EXPRESSION,
    DeletionSchedule,
    ObservabilityStack,
)

# Lambda に配布するコードのルート（リポジトリの src。message_api パッケージを含む）
SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"

# Lambda のハンドラ（エントリーポイント）
API_HANDLER = "message_api.api.handler.lambda_handler"
AUTHORIZER_HANDLER = "message_api.api.authorizer.lambda_handler"
DELETION_WORKER_HANDLER = "message_api.workers.deletion_worker.lambda_handler"
STALE_JOB_REAPER_HANDLER = "message_api.workers.stale_job_reaper.lambda_handler"

# Lambda のタイムアウト。API ハンドラは Sync_Timeout（既定 25 秒）より長くする（要件 16.4）。
API_HANDLER_TIMEOUT = Duration.seconds(60)
AUTHORIZER_TIMEOUT = Duration.seconds(5)
DELETION_WORKER_TIMEOUT = Duration.minutes(5)
STALE_JOB_REAPER_TIMEOUT = Duration.minutes(2)

# API Gateway の統合タイムアウト。既定の上限（29 秒）を超える値で、API ハンドラの Lambda
# タイムアウトと同じにする。29 秒を超えるにはアカウントのサービスクォータの引き上げが必要
# （デプロイ前の手順。cdk/README.md の「デプロイ前の手順」を参照）。
INTEGRATION_TIMEOUT = Duration.seconds(60)

# オーソライザーの結果のキャッシュ TTL（要件 1.9）
AUTHORIZER_CACHE_TTL = Duration.seconds(60)

# (パス, HTTP メソッド) の一覧。openapi/message-api-v1.yaml の paths（操作 37 + /health）と
# 一致させる（cdk/tests/test_compute_stack.py が確かめる）。/health だけが認証なし。
HEALTH_PATH = "health"
_PROJECT = "v1/projects/{project_id}"
_EVENT = f"{_PROJECT}/events/{{event_id}}"
OPERATIONS: list[tuple[str, str]] = [
    ("health", "GET"),
    ("v1/platforms", "GET"),
    ("v1/style-presets", "GET"),
    # Project
    ("v1/projects", "POST"),
    ("v1/projects", "GET"),
    (_PROJECT, "GET"),
    (_PROJECT, "PATCH"),
    (_PROJECT, "DELETE"),
    # Event
    ("v1/events", "GET"),
    (f"{_PROJECT}/events", "POST"),
    (f"{_PROJECT}/events", "GET"),
    (_EVENT, "GET"),
    (_EVENT, "PATCH"),
    (_EVENT, "DELETE"),
    # Info（Project と Event のそれぞれ 4 操作）
    (f"{_PROJECT}/info", "GET"),
    (f"{_PROJECT}/info/{{key}}", "GET"),
    (f"{_PROJECT}/info/{{key}}", "PUT"),
    (f"{_PROJECT}/info/{{key}}", "DELETE"),
    (f"{_EVENT}/info", "GET"),
    (f"{_EVENT}/info/{{key}}", "GET"),
    (f"{_EVENT}/info/{{key}}", "PUT"),
    (f"{_EVENT}/info/{{key}}", "DELETE"),
    # Document（Project と Event のそれぞれ 5 操作）
    (f"{_PROJECT}/documents", "POST"),
    (f"{_PROJECT}/documents", "GET"),
    (f"{_PROJECT}/documents/{{document_id}}", "GET"),
    (f"{_PROJECT}/documents/{{document_id}}", "PATCH"),
    (f"{_PROJECT}/documents/{{document_id}}", "DELETE"),
    (f"{_EVENT}/documents", "POST"),
    (f"{_EVENT}/documents", "GET"),
    (f"{_EVENT}/documents/{{document_id}}", "GET"),
    (f"{_EVENT}/documents/{{document_id}}", "PATCH"),
    (f"{_EVENT}/documents/{{document_id}}", "DELETE"),
    # 生成・校正・再生成・履歴
    (f"{_PROJECT}/generation-jobs", "POST"),
    (f"{_PROJECT}/generation-jobs/{{job_id}}", "GET"),
    (f"{_PROJECT}/generation-jobs/{{job_id}}/regenerations", "POST"),
    (f"{_PROJECT}/candidates", "GET"),
    (f"{_PROJECT}/candidates/{{candidate_id}}", "GET"),
    # Owner 単位の削除
    ("v1/owners/{owner_id}", "DELETE"),
]


class ComputeStack(Stack):
    """Lambda と API Gateway を持つスタック。"""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        env_config: EnvConfig,
        data_stack: DataStack,
        config_stack: ConfigStack,
        observability_stack: ObservabilityStack,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        self._env_config = env_config
        self._table = data_stack.table
        self._table_key = data_stack.key

        self._code, self._layers = self._build_code_and_layers()
        namespace = metrics_namespace(env_config.name)

        common_env = {
            "TABLE_NAME": self._table.table_name,
            "MESSAGE_API_ENV": env_config.name,
            "POWERTOOLS_METRICS_NAMESPACE": namespace,
            "LOG_LEVEL": "INFO",
        }

        # 設定値を読む SSM パラメータの名前と、同期レスポンスの待ち時間、生成モデルの設定
        api_env = {
            **common_env,
            "POWERTOOLS_SERVICE_NAME": "message-api",
            "MODEL_ID_PARAMETER_NAME": config_stack.model_id_parameter.parameter_name,
            "PLATFORMS_PARAMETER_NAME": config_stack.platforms_parameter.parameter_name,
            "STYLE_PRESETS_PARAMETER_NAME": config_stack.style_presets_parameter.parameter_name,
            "SYNC_TIMEOUT_SECONDS": str(env_config.sync_timeout_seconds),
            # モデル識別子は EnvConfig の model_id だけで決まる。変更して適用すれば、
            # Lambda の設定が更新され、適用後の Job は新しい識別子を使う（要件 24.4）。
            "MESSAGE_API_MODEL_ID": env_config.model_id,
            # 秘密情報は値ではなく ARN（名前）だけを渡し、Lambda が実行時に Secrets Manager から
            # 読み込む（要件 24.3）。
            "CLIENT_CREDENTIALS_SECRET_ARN": config_stack.client_credentials_secret.secret_arn,
        }
        if env_config.model_mode:
            # 空でなければ切り替える（dev で "mock" にすると Mock_Model を使う）
            api_env["MESSAGE_API_MODEL"] = env_config.model_mode

        self.api_function = self._function(
            "ApiFunction",
            handler=API_HANDLER,
            timeout=API_HANDLER_TIMEOUT,
            memory_size=512,
            log_group=observability_stack.api_log_group,
            environment=api_env,
        )
        self.authorizer_function = self._function(
            "AuthorizerFunction",
            handler=AUTHORIZER_HANDLER,
            timeout=AUTHORIZER_TIMEOUT,
            memory_size=256,
            log_group=observability_stack.authorizer_log_group,
            environment={**common_env, "POWERTOOLS_SERVICE_NAME": "message-api-authorizer"},
        )
        self.deletion_worker_function = self._function(
            "DeletionWorkerFunction",
            handler=DELETION_WORKER_HANDLER,
            timeout=DELETION_WORKER_TIMEOUT,
            memory_size=256,
            log_group=observability_stack.deletion_worker_log_group,
            environment={**common_env, "POWERTOOLS_SERVICE_NAME": "message-api-deletion-worker"},
        )

        self.stale_job_reaper_function = self._function(
            "StaleJobReaperFunction",
            handler=STALE_JOB_REAPER_HANDLER,
            timeout=STALE_JOB_REAPER_TIMEOUT,
            memory_size=256,
            log_group=observability_stack.stale_job_reaper_log_group,
            environment={
                **common_env,
                "POWERTOOLS_SERVICE_NAME": "message-api-stale-job-reaper",
                "SYNC_TIMEOUT_SECONDS": str(env_config.sync_timeout_seconds),
            },
        )
        self._grant_api_function(config_stack, namespace)
        self._grant_authorizer_function()
        self._grant_deletion_worker_function()
        self._grant_stale_job_reaper_function()

        # 削除ワーカーの定期起動。Lambda と同じスタックに置き、スタック間の循環参照を避ける。
        self.deletion_schedule = DeletionSchedule(
            self,
            "DeletionSchedule",
            env_config=env_config,
            function=self.deletion_worker_function,
        )
        # 停滞 Job の回収ワーカーの定期起動（5 分ごと。要件 24.8）。
        self.stale_job_reaper_schedule = DeletionSchedule(
            self,
            "StaleJobReaperSchedule",
            env_config=env_config,
            function=self.stale_job_reaper_function,
            schedule_expression=STALE_JOB_REAPER_SCHEDULE_EXPRESSION,
            name_suffix="stale-job-reaper",
            description="停滞した Generation_Job の回収ワーカーの定期起動（要件 24.8）",
        )

        self._define_rest_api()

    # ---- Lambda ----

    def _build_code_and_layers(self) -> tuple[lambda_.Code, list[lambda_.ILayerVersion]]:
        """Lambda のコードと層を作る。

        配布方法（最小で動く方法）:
        - boto3 は Lambda のランタイムに同梱されているため、配布しない。
        - aws-lambda-powertools は、AWS 公開の Lambda 層（x86_64、Python 3.12）を使う。
          層の ARN は AWS 公開の SSM パラメータから、デプロイ時に最新版へ解決する。
          版を固定したい場合は、SSM パラメータの `latest` を版番号に置き換える。
        - アプリのコードは、リポジトリの src を 1 つのアセットにして 3 つの Lambda で共有する。
          `__pycache__`、`*.pyc`、`*.egg-info` は除外する。
        """
        code = lambda_.Code.from_asset(
            str(SOURCE_ROOT),
            exclude=["**/__pycache__", "**/*.pyc", "*.egg-info", "**/*.egg-info"],
        )
        layer_arn = ssm.StringParameter.value_for_string_parameter(
            self, "/aws/service/powertools/python/x86_64/python3.12/latest"
        )
        layer = lambda_.LayerVersion.from_layer_version_arn(self, "PowertoolsLayer", layer_arn)
        return code, [layer]

    def _function(
        self,
        construct_id: str,
        *,
        handler: str,
        timeout: Duration,
        memory_size: int,
        log_group,
        environment: dict[str, str],
    ) -> lambda_.Function:
        return lambda_.Function(
            self,
            construct_id,
            function_name=f"message-api-{self._env_config.name}-{_slug(construct_id)}",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler=handler,
            code=self._code,
            layers=self._layers,
            timeout=timeout,
            memory_size=memory_size,
            log_group=log_group,
            environment=environment,
        )

    # ---- 権限（最小権限） ----

    def _table_arns(self) -> list[str]:
        """テーブルと、そのすべてのインデックスの ARN。"""
        return [self._table.table_arn, f"{self._table.table_arn}/index/*"]

    def _gsi1_arn(self) -> str:
        return f"{self._table.table_arn}/index/{DataStack.GSI1_NAME}"

    def _add_key_statement(self, function: lambda_.Function, actions: list[str]) -> None:
        # KMS キーは別スタックにある。キーのポリシーを書き換えるとスタック間で循環するため、
        # ロール側（ID ベース）のポリシーだけで許可する（キーの既定ポリシーが IAM に委任している）。
        function.add_to_role_policy(
            iam.PolicyStatement(actions=actions, resources=[self._table_key.key_arn])
        )

    def _grant_api_function(self, config_stack: ConfigStack, namespace: str) -> None:
        fn = self.api_function
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:BatchGetItem",
                    "dynamodb:Query",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:BatchWriteItem",
                    "dynamodb:ConditionCheckItem",
                ],
                resources=self._table_arns(),
            )
        )
        self._add_key_statement(fn, ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"])
        # 秘密情報の読み取り（実行時に Secrets Manager から読む。要件 24.3）。
        # キーは別スタックにあるため、ロール側のポリシーだけで許可する。
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["secretsmanager:GetSecretValue"],
                resources=[config_stack.client_credentials_secret.secret_arn],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(actions=["kms:Decrypt"], resources=[config_stack.key.key_arn])
        )
        # 設定の SSM パラメータ（読み取りのみ）
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:GetParameter", "ssm:GetParameters"],
                resources=[
                    p.parameter_arn
                    for p in (
                        config_stack.model_id_parameter,
                        config_stack.platforms_parameter,
                        config_stack.style_presets_parameter,
                    )
                ],
            )
        )
        # 東京リージョンのオンデマンドの基盤モデルだけを呼び出せる。
        # Converse API の呼び出しに必要な IAM アクションは bedrock:InvokeModel だけ
        # （ConverseStream は別アクションの InvokeModelWithResponseStream だが、使わない）。
        # 推論プロファイル（apac.* など）を使う場合は、そのプロファイルの ARN を追加する。
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:{self.partition}:bedrock:{self.region}::foundation-model/"
                    f"{self._env_config.model_id}"
                ],
            )
        )
        # カスタムメトリクスは、この環境の名前空間にだけ出せる
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={"StringEquals": {"cloudwatch:namespace": namespace}},
            )
        )

    def _grant_authorizer_function(self) -> None:
        fn = self.authorizer_function
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query"],
                resources=[self._table.table_arn, self._gsi1_arn()],
            )
        )
        self._add_key_statement(fn, ["kms:Decrypt"])

    def _grant_deletion_worker_function(self) -> None:
        fn = self.deletion_worker_function
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:Query",
                    "dynamodb:Scan",
                    "dynamodb:DeleteItem",
                    "dynamodb:BatchWriteItem",
                    "dynamodb:UpdateItem",
                ],
                resources=self._table_arns(),
            )
        )
        self._add_key_statement(fn, ["kms:Decrypt", "kms:GenerateDataKey"])

    def _grant_stale_job_reaper_function(self) -> None:
        """回収ワーカーは DynamoDB の読み書きだけ（Scan、GetItem/Query、PutItem）。"""
        fn = self.stale_job_reaper_function
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:Scan", "dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem"],
                resources=self._table_arns(),
            )
        )
        self._add_key_statement(fn, ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey"])

    # ---- API Gateway ----

    def _define_rest_api(self) -> None:
        env_name = self._env_config.name
        self.api = apigw.RestApi(
            self,
            "RestApi",
            rest_api_name=f"message-api-{env_name}",
            description="Message_API のリージョン REST API",
            # 既定のエンドポイントは HTTPS のみ。TLS 1.2 以上の強制は、独自ドメインの
            # SecurityPolicy（下の _define_custom_domain）で行う。
            endpoint_types=[apigw.EndpointType.REGIONAL],
            # Usage Plan の流量キーは、オーソライザーが usageIdentifierKey で返す（要件 22）
            api_key_source_type=apigw.ApiKeySourceType.AUTHORIZER,
            deploy_options=apigw.StageOptions(stage_name=env_name),
            # 本文の最大サイズは API Gateway の上限（10 MB）に任せ、256 KB の判定はアプリ側で行う。
        )

        authorizer = apigw.RequestAuthorizer(
            self,
            "Authorizer",
            handler=self.authorizer_function,
            # キャッシュはトークンごと。オーソライザーは、認証できた API_Client にステージの
            # すべての経路を許可するポリシーを返す（操作ごとの許可はない）ので、経路をまたいで
            # 同じキャッシュを使ってよい。API_Client の分離はデータのキーで行う。
            identity_sources=[apigw.IdentitySource.header("Authorization")],
            # キャッシュは 60 秒。失効の反映は最大 60 秒遅れる（要件 1.9）。
            results_cache_ttl=AUTHORIZER_CACHE_TTL,
        )

        # 統合タイムアウトは 29 秒を超える値（アカウントのクォータの引き上げが必要）
        # 呼び出しの許可は、メソッドごとではなく、この REST API 全体に 1 つだけ付ける。
        # メソッドごと（既定）だと 38 経路 × 2（コンソールのテスト用を含む）の文が Lambda の
        # リソースポリシーに入り、上限の 20 KB を超えてデプロイが失敗する。
        integration = apigw.LambdaIntegration(
            self.api_function,
            proxy=True,
            timeout=INTEGRATION_TIMEOUT,
            scope_permission_to_method=False,
        )

        for path, http_method in OPERATIONS:
            resource = self.api.root
            for part in path.split("/"):
                resource = resource.get_resource(part) or resource.add_resource(part)
            if path == HEALTH_PATH:
                # ヘルスチェックは認証なしで、流量制限の対象にもならない（要件 22.3）
                resource.add_method(
                    http_method, integration, authorization_type=apigw.AuthorizationType.NONE
                )
            else:
                resource.add_method(
                    http_method,
                    integration,
                    authorizer=authorizer,
                    # API キー（流量キー）を要求して、Usage Plan を適用する
                    api_key_required=True,
                )

        # API Gateway が自分で返すエラーも、共通のエラー形式（ErrorResponse）にそろえる
        add_gateway_responses(self.api)

        self._define_usage_plan()
        self._define_custom_domain()

    def _define_usage_plan(self) -> None:
        """既定の Usage Plan と、EnvConfig に書いた API_Client ごとの Usage Plan を作る。

        - 既定の Usage Plan は EnvConfig の rate_limit_per_second と rate_limit_burst を適用する
          （上限を設定していない API_Client の既定は 10。要件 22.1）。
        - 流量キー（API キーの値）ごとにバケットが独立するため、ほかの API_Client の流量に
          影響しない（要件 22.7）。
        - 上限を超えた要求は統合（Lambda）の前段で 429 になり、Generation_Job は作られない。
          Retry-After は gateway_responses.py が 1 秒で返す（バケットは秒単位で補充。要件 22.3）。
        - /health は api_key_required=False で、Usage Plan の対象外。
        """
        plan = self.api.add_usage_plan(
            "UsagePlan",
            name=f"message-api-{self._env_config.name}",
            throttle=apigw.ThrottleSettings(
                rate_limit=self._env_config.rate_limit_per_second,
                burst_limit=self._env_config.rate_limit_burst,
            ),
        )
        plan.add_api_stage(stage=self.api.deployment_stage)
        # 既定の API キーを 1 つ作る。API キーはオーソライザーが返す流量キー
        # （usageIdentifierKey）と値が一致したときに使われる。
        # 運用者は API_Client ごとに、その流量キーを値にした API キーを追加し、
        # この Usage Plan に関連付ける（手順は cdk/README.md）。
        key = self.api.add_api_key(
            "DefaultApiKey", api_key_name=f"message-api-{self._env_config.name}"
        )
        plan.add_api_key(key)
        self.usage_plan = plan
        # 上限を個別に設定する API_Client。範囲外の上限は synth でエラーになる（要件 22.1）。
        self.client_usage_plans: list[ApiClientUsagePlan] = []
        for client in self._env_config.api_clients:
            self.client_usage_plans.append(
                ApiClientUsagePlan(
                    self,
                    f"ClientUsagePlan-{client.client_id}",
                    api=self.api,
                    stage=self.api.deployment_stage,
                    client_id=client.client_id,
                    usage_identifier_key=client.usage_identifier_key,
                    rate_limit=client.rate_limit_per_second,
                    burst_limit=client.burst_limit or client.rate_limit_per_second * 2,
                )
            )

    def _define_custom_domain(self) -> None:
        """独自ドメインを使う場合だけ、TLS 1.2 以上を強制するドメインを作る。"""
        cfg = self._env_config
        if not (cfg.api_domain_name and cfg.api_certificate_arn):
            return
        domain = apigw.DomainName(
            self,
            "DomainName",
            domain_name=cfg.api_domain_name,
            certificate=acm.Certificate.from_certificate_arn(
                self, "Certificate", cfg.api_certificate_arn
            ),
            endpoint_type=apigw.EndpointType.REGIONAL,
            security_policy=apigw.SecurityPolicy.TLS_1_2,
        )
        domain.add_base_path_mapping(self.api, stage=self.api.deployment_stage)


def _slug(construct_id: str) -> str:
    """ "ApiFunction" を "api" のような関数名の部品にする。"""
    return {
        "ApiFunction": "api",
        "AuthorizerFunction": "authorizer",
        "DeletionWorkerFunction": "deletion-worker",
        "StaleJobReaperFunction": "stale-job-reaper",
    }[construct_id]
