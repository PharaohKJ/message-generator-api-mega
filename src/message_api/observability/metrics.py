"""メトリクス（要件 23.4）。Powertools Metrics で EMF 形式を標準出力へ出す。

API_Client ごと（ディメンション ``api_client_id``）と Message_API 全体（ディメンションなし）の
両方に記録する。認証に失敗したリクエストは API_Client が分からないので、全体にだけ記録する。
処理時間の 50 パーセンタイルと 95 パーセンタイル、4xx と 5xx の割合は、CloudWatch 側で
ProcessingTime の統計と件数のメトリクスの計算式から求める。
"""

from __future__ import annotations

import os

from aws_lambda_powertools.metrics import EphemeralMetrics, MetricUnit

from message_api.observability.constants import (
    DEFAULT_ENV_NAME,
    ENV_NAME_VARIABLE,
    KEY_API_CLIENT_ID,
    METRIC_HTTP_4XX_COUNT,
    METRIC_HTTP_5XX_COUNT,
    METRIC_INPUT_TOKENS,
    METRIC_MODEL_INVOCATION_COUNT,
    METRIC_OUTPUT_TOKENS,
    METRIC_PROCESSING_TIME,
    METRIC_REQUEST_COUNT,
    metrics_namespace,
)


def current_namespace() -> str:
    """環境変数 MESSAGE_API_ENV から名前空間を決める。"""
    return metrics_namespace(os.environ.get(ENV_NAME_VARIABLE) or DEFAULT_ENV_NAME)


def _flush(
    namespace: str,
    api_client_id: str | None,
    values: list[tuple[str, MetricUnit, float]],
) -> None:
    """全体（ディメンションなし）と API_Client ごとの 2 通りで記録する。"""
    targets: list[str | None] = [None]
    if api_client_id:
        targets.append(api_client_id)
    for client in targets:
        metrics = EphemeralMetrics(namespace=namespace)
        if client is not None:
            metrics.add_dimension(name=KEY_API_CLIENT_ID, value=client)
        for name, unit, value in values:
            metrics.add_metric(name=name, unit=unit, value=value)
        metrics.flush_metrics()


def record_request_metrics(
    *,
    duration_ms: float,
    http_status: int,
    api_client_id: str | None = None,
    namespace: str | None = None,
) -> None:
    """リクエスト 1 件分のメトリクスを記録する（ヘルスチェックでは呼ばない）。

    リクエスト数、処理時間（ミリ秒）、HTTP 4xx と 5xx の件数（該当しなければ 0）を出す。
    """
    values: list[tuple[str, MetricUnit, float]] = [
        (METRIC_REQUEST_COUNT, MetricUnit.Count, 1),
        (METRIC_PROCESSING_TIME, MetricUnit.Milliseconds, max(duration_ms, 0.0)),
        (METRIC_HTTP_4XX_COUNT, MetricUnit.Count, 1 if 400 <= http_status < 500 else 0),
        (METRIC_HTTP_5XX_COUNT, MetricUnit.Count, 1 if 500 <= http_status < 600 else 0),
    ]
    _flush(namespace or current_namespace(), api_client_id, values)


def record_model_usage_metrics(
    *,
    input_tokens: int,
    output_tokens: int,
    api_client_id: str | None = None,
    invocations: int = 1,
    namespace: str | None = None,
) -> None:
    """生成モデルの呼び出し回数と、入力と出力のトークン使用量を記録する。"""
    values: list[tuple[str, MetricUnit, float]] = [
        (METRIC_MODEL_INVOCATION_COUNT, MetricUnit.Count, invocations),
        (METRIC_INPUT_TOKENS, MetricUnit.Count, max(input_tokens, 0)),
        (METRIC_OUTPUT_TOKENS, MetricUnit.Count, max(output_tokens, 0)),
    ]
    _flush(namespace or current_namespace(), api_client_id, values)
