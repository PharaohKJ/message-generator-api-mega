"""監視のスタック（CloudWatch Logs、保存クエリ、メトリクスフィルター、削除ワーカーの定期起動）。

Lambda 関数そのものはここで定義しない（タスク 11.2）。ロググループは属性として公開し、
削除ワーカーの Lambda は `DeletionSchedule` に後から渡す。

初版では運用者への通知（CloudWatch Alarms と SNS）を作らない（要件 23.5 は【あとで】）。
また、CloudWatch ダッシュボードも作らない。
"""

from aws_cdk import RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_scheduler as scheduler
from constructs import Construct

from config import EnvConfig
from observability_constants import (
    COMPONENT_API,
    COMPONENT_AUTHORIZER,
    COMPONENT_DELETION_WORKER,
    COMPONENT_STALE_JOB_REAPER,
    LogField,
    MetricName,
    log_group_name,
    metrics_namespace,
)

# 削除ワーカーの起動間隔。要件 21.5、21.6 の「24 時間以内」を、1 時間ごとの掃き取りで満たす。
DELETION_SCHEDULE_EXPRESSION = "rate(1 hour)"
# 停滞 Job の回収ワーカーの起動間隔。要件 24.8 の「Sync_Timeout を過ぎてから 5 分以内」を
# 満たすため 5 分ごとにする（1 分ごとにはしない。初版では Scan で足りる規模）。
STALE_JOB_REAPER_SCHEDULE_EXPRESSION = "rate(5 minutes)"


class DeletionSchedule(Construct):
    """削除ワーカーの Lambda を EventBridge Scheduler で定期起動する構成要素（要件 21.5、21.6）。

    11.2 で Lambda を作った後に、`DeletionSchedule(scope, id, function=...)` で呼び出す。
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        env_config: EnvConfig,
        function: lambda_.IFunction,
        schedule_expression: str = DELETION_SCHEDULE_EXPRESSION,
        name_suffix: str = "deletion-worker",
        description: str = "削除ワーカーの定期起動（保持期間切れと Owner_ID 単位の削除の掃き取り）",
    ) -> None:
        super().__init__(scope, construct_id)

        # Scheduler が Lambda を起動するための実行ロール
        self.role = iam.Role(
            self,
            "Role",
            assumed_by=iam.ServicePrincipal("scheduler.amazonaws.com"),
        )
        function.grant_invoke(self.role)

        self.schedule = scheduler.CfnSchedule(
            self,
            "Schedule",
            name=f"message-api-{env_config.name}-{name_suffix}",
            description=description,
            schedule_expression=schedule_expression,
            # 実行時間帯の幅は設けない。
            flexible_time_window=scheduler.CfnSchedule.FlexibleTimeWindowProperty(mode="OFF"),
            target=scheduler.CfnSchedule.TargetProperty(
                arn=function.function_arn,
                role_arn=self.role.role_arn,
                # 掃き取りの再試行は次回の起動でも行われるため、再試行は少なくてよい。
                retry_policy=scheduler.CfnSchedule.RetryPolicyProperty(
                    maximum_retry_attempts=2,
                    maximum_event_age_in_seconds=3600,
                ),
            ),
        )


class ObservabilityStack(Stack):
    """ロググループ、Logs Insights の保存クエリ、メトリクスフィルターを持つスタック。"""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        env_config: EnvConfig,
        deletion_worker_function: lambda_.IFunction | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        removal_policy = RemovalPolicy.RETAIN if env_config.protect_data else RemovalPolicy.DESTROY
        env_name = env_config.name

        # ログ本体には入力文や Candidate の本文を記録しない（要件 23.3）ため、
        # KMS のカスタマーマネージドキーは使わず、CloudWatch Logs の既定の暗号化に任せる。
        def _log_group(construct_id: str, component: str) -> logs.LogGroup:
            return logs.LogGroup(
                self,
                construct_id,
                log_group_name=log_group_name(env_name, component),
                # 記録から 90 日以内のログを検索できるようにする（要件 23.7）
                retention=logs.RetentionDays.THREE_MONTHS,
                removal_policy=removal_policy,
            )

        # 11.2 が Lambda に割り当てられるよう、属性として公開する。
        self.api_log_group = _log_group("ApiLogGroup", COMPONENT_API)
        self.authorizer_log_group = _log_group("AuthorizerLogGroup", COMPONENT_AUTHORIZER)
        self.deletion_worker_log_group = _log_group(
            "DeletionWorkerLogGroup", COMPONENT_DELETION_WORKER
        )

        self.stale_job_reaper_log_group = _log_group(
            "StaleJobReaperLogGroup", COMPONENT_STALE_JOB_REAPER
        )
        self.metrics_namespace = metrics_namespace(env_name)
        self._define_saved_queries(env_name)
        self._define_metric_filters()

        # 削除ワーカーの Lambda が渡された場合だけ、定期起動を作る。
        self.deletion_schedule: DeletionSchedule | None = None
        if deletion_worker_function is not None:
            self.deletion_schedule = DeletionSchedule(
                self,
                "DeletionSchedule",
                env_config=env_config,
                function=deletion_worker_function,
            )

    def _define_saved_queries(self, env_name: str) -> None:
        """Logs Insights の保存クエリを定義する（要件 23.7）。"""
        # API ハンドラとオーソライザーのログが検索の対象（認証の失敗もここに記録される）
        targets = [self.api_log_group.log_group_name, self.authorizer_log_group.log_group_name]
        columns = ", ".join(
            [
                "@timestamp",
                LogField.OPERATION,
                LogField.API_CLIENT_ID,
                LogField.JOB_ID,
                LogField.CORRELATION_ID,
                LogField.HTTP_STATUS,
                LogField.ERROR_CODE,
                LogField.DURATION_MS,
            ]
        )
        queries = {
            "ByJobId": (
                "search-by-job-id",
                # 'JOB_ID_HERE' を検索する Job_ID に書き換えて使う
                f"fields {columns}\n| filter {LogField.JOB_ID} = 'JOB_ID_HERE'\n"
                "| sort @timestamp desc\n| limit 200",
            ),
            "ByCorrelationId": (
                "search-by-correlation-id",
                f"fields {columns}\n| filter {LogField.CORRELATION_ID} = 'CORRELATION_ID_HERE'\n"
                "| sort @timestamp desc\n| limit 200",
            ),
            "Errors5xx": (
                "errors-5xx",
                f"fields {columns}\n| filter {LogField.HTTP_STATUS} >= 500\n"
                "| sort @timestamp desc\n| limit 200",
            ),
        }
        for construct_id, (suffix, query_string) in queries.items():
            logs.CfnQueryDefinition(
                self,
                f"Query{construct_id}",
                name=f"message-api-{env_name}/{suffix}",
                query_string=query_string,
                log_group_names=targets,
            )

    def _define_metric_filters(self) -> None:
        """構造化ログの http_status から 5xx の数を数えるメトリクスフィルター。

        処理時間、生成モデルの呼び出し回数、トークンの使用量は、アプリ側が
        Powertools Metrics で同じ名前空間（`MessageApi/<env>`）に出す（要件 23.4）。
        """
        logs.MetricFilter(
            self,
            "Http5xxFilter",
            log_group=self.api_log_group,
            metric_namespace=self.metrics_namespace,
            metric_name=MetricName.HTTP_5XX_COUNT.value,
            filter_pattern=logs.FilterPattern.all(
                logs.FilterPattern.exists(f"$.{LogField.HTTP_STATUS}"),
                logs.FilterPattern.number_value(f"$.{LogField.HTTP_STATUS}", ">=", 500),
            ),
            metric_value="1",
            default_value=0,
        )
