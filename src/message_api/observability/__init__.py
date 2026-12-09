"""監視（構造化ログとメトリクス）。要件 23.1〜23.4、23.7。

api/app.py では ``request_observability`` で 1 リクエストを囲み、応答が決まったら
``obs.set_result(...)`` を呼ぶ。ログとメトリクスは、ブロックを抜けるときに 1 回ずつ出る。
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from logging import Logger, getLogger  # サブモジュール logging と名前が重なるため個別に取り込む

from message_api.observability.logging import (
    RequestLog,
    configure_logging,
    log_request,
    redact,
)
from message_api.observability.metrics import (
    record_model_usage_metrics,
    record_request_metrics,
)

__all__ = [
    "RequestLog",
    "RequestObservation",
    "configure_logging",
    "record_model_usage_metrics",
    "record_request_metrics",
    "redact",
    "request_observability",
]


class RequestObservation:
    """1 リクエストの観測結果。``set_result`` を何度呼んでも、出力は 1 回だけ。"""

    def __init__(self, operation: str | None) -> None:
        self.operation = operation
        self.http_status: int | None = None
        self.error_code: str | None = None
        self.job_ids: list[str] = []
        self.correlation_id: str | None = None
        self.api_client_id: str | None = None

    def set_result(
        self,
        http_status: int,
        error_code: str | None = None,
        job_ids: Iterable[str] = (),
        correlation_id: str | None = None,
        api_client_id: str | None = None,
    ) -> None:
        """応答の結果を設定する。Job_ID は、すでに設定した分に追加する（重複は除く）。"""
        self.http_status = http_status
        self.error_code = error_code
        for job_id in job_ids:
            if job_id and job_id not in self.job_ids:
                self.job_ids.append(job_id)
        if correlation_id is not None:
            self.correlation_id = correlation_id
        if api_client_id is not None:
            self.api_client_id = api_client_id


@contextmanager
def request_observability(
    operation: str | None,
    *,
    logger: Logger | None = None,
    namespace: str | None = None,
) -> Iterator[RequestObservation]:
    """処理時間を測り、ブロックを抜けるときにログとメトリクスを 1 回ずつ出す。

    ヘルスチェックでは使わない。未処理の例外で抜けた場合は、HTTP 500 として記録し、
    例外はそのまま送出する（例外のメッセージは記録しない）。
    """
    received_at = datetime.now(UTC)
    started = time.perf_counter()
    obs = RequestObservation(operation)
    try:
        yield obs
    except BaseException:
        if obs.http_status is None:
            obs.http_status = 500
        raise
    finally:
        duration_ms = (time.perf_counter() - started) * 1000
        status = obs.http_status if obs.http_status is not None else 500
        log_request(
            logger or getLogger("message_api"),
            RequestLog(
                received_at=received_at,
                operation=obs.operation,
                http_status=status,
                duration_ms=duration_ms,
                api_client_id=obs.api_client_id,
                job_ids=tuple(obs.job_ids),
                correlation_id=obs.correlation_id,
                error_code=obs.error_code,
            ),
        )
        record_request_metrics(
            duration_ms=duration_ms,
            http_status=status,
            api_client_id=obs.api_client_id,
            namespace=namespace,
        )
