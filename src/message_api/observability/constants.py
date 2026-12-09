"""ログのフィールド名とメトリクス名の定数。

値は cdk/observability_constants.py の ``LogField``、``MetricName`` と同じにする
（tests/unit/test_observability.py で一致を確かめる）。
"""

from __future__ import annotations

# 構造化ログのフィールド名（要件 23.1）
KEY_JOB_ID = "job_id"
KEY_CORRELATION_ID = "correlation_id"
KEY_API_CLIENT_ID = "api_client_id"
KEY_OPERATION = "operation"
KEY_HTTP_STATUS = "http_status"
KEY_ERROR_CODE = "error_code"
KEY_DURATION_MS = "duration_ms"

# メトリクス名（要件 23.4）
METRIC_PROCESSING_TIME = "ProcessingTime"
METRIC_REQUEST_COUNT = "RequestCount"
METRIC_HTTP_4XX_COUNT = "Http4xxCount"
METRIC_HTTP_5XX_COUNT = "Http5xxCount"
METRIC_MODEL_INVOCATION_COUNT = "ModelInvocationCount"
METRIC_INPUT_TOKENS = "InputTokens"
METRIC_OUTPUT_TOKENS = "OutputTokens"

# 環境名を渡す環境変数
ENV_NAME_VARIABLE = "MESSAGE_API_ENV"
DEFAULT_ENV_NAME = "dev"


def metrics_namespace(env_name: str) -> str:
    """メトリクスの名前空間（例: MessageApi/dev）。cdk 側の同名の関数と同じ値。"""
    return f"MessageApi/{env_name}"
