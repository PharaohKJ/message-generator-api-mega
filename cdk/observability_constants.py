"""監視（ログとメトリクス）の名前の定数。

アプリ側（Powertools Logger / Metrics）は、ここと同じ値を使う。
- メトリクスの名前空間は `metrics_namespace(env_name)` の値を、
  Powertools Metrics の namespace に渡す。
- 構造化ログのフィールド名は `LogField` の値と一致させる（要件 23.1）。
"""

from enum import StrEnum


def metrics_namespace(env_name: str) -> str:
    """API ハンドラが出すカスタムメトリクスの名前空間（例: MessageApi/dev）。"""
    return f"MessageApi/{env_name}"


def log_group_name(env_name: str, component: str) -> str:
    """ロググループ名（例: /message-api/dev/api）。"""
    return f"/message-api/{env_name}/{component}"


# ロググループの構成要素名
COMPONENT_API = "api"
COMPONENT_AUTHORIZER = "authorizer"
COMPONENT_DELETION_WORKER = "deletion-worker"
COMPONENT_STALE_JOB_REAPER = "stale-job-reaper"

# 構造化ログの保持期間（日）。要件 23.7（記録から 90 日以内のログを検索できる）。
LOG_RETENTION_DAYS = 90


class LogField(StrEnum):
    """構造化ログのフィールド名（要件 23.1）。"""

    JOB_ID = "job_id"
    CORRELATION_ID = "correlation_id"
    API_CLIENT_ID = "api_client_id"
    OPERATION = "operation"
    HTTP_STATUS = "http_status"
    ERROR_CODE = "error_code"
    DURATION_MS = "duration_ms"


class MetricName(StrEnum):
    """カスタムメトリクスの名前（要件 23.4）。"""

    # 受信から応答までの処理時間（単位: ミリ秒）
    PROCESSING_TIME = "ProcessingTime"
    # リクエスト数
    REQUEST_COUNT = "RequestCount"
    # HTTP 4xx / 5xx の応答数（割合はメトリクスの計算式で求める）
    HTTP_4XX_COUNT = "Http4xxCount"
    HTTP_5XX_COUNT = "Http5xxCount"
    # 生成モデルの呼び出し回数
    MODEL_INVOCATION_COUNT = "ModelInvocationCount"
    # 生成モデルへの入力・出力のトークン使用量
    INPUT_TOKENS = "InputTokens"
    OUTPUT_TOKENS = "OutputTokens"


# メトリクスフィルターが 5xx を数えるときの名前（ログの http_status から抽出する）
LOG_DERIVED_5XX_METRIC = MetricName.HTTP_5XX_COUNT
