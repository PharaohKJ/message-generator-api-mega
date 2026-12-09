"""ヘルスチェックのユースケース（GET /health、要件 23.6、23.8、23.9、24.6）。

保存データを読み書きできる間は 200、読み書きできないとき、または起動時に必要な
秘密情報・設定を読み込めなかったときは 503 を返す。
応答に含めるのは状態とサービス名・版だけで、API_Client の情報、Owner_ID、保存データ、
設定の値、読み込めなかった項目の名前は含めない。生成モデルは呼び出さない。
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any, Protocol

from message_api.api.dispatcher import ApiResponse
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import build_error, error_body_to_dict

logger = logging.getLogger(__name__)

SERVICE_NAME = "message-api"
SERVICE_VERSION = "0.1.0"

STATUS_OK = "ok"
STATUS_UNAVAILABLE = "unavailable"


class HealthProbe(Protocol):
    """保存データを読み書きできるかを確かめるプローブ。"""

    def check(self) -> bool:
        """読み書きできれば True を返す。できないときは False を返すか、例外を送出する。"""
        ...


def _body(status: str) -> dict[str, Any]:
    """応答の本文。状態と最小限の識別だけを持つ。

    異常のときは、共通のエラー形式（要件 14.1）の項目も持つ。
    error_code は service_unavailable、retryable は true、job_id は null。
    """
    body: dict[str, Any] = {"status": status, "service": SERVICE_NAME, "version": SERVICE_VERSION}
    if status == STATUS_UNAVAILABLE:
        error = build_error(ErrorCode.SERVICE_UNAVAILABLE, "サービスを利用できません")
        body.update(error_body_to_dict(error))
    return body


def check_health(probe: HealthProbe, *, startup_errors: Sequence[str] = ()) -> ApiResponse:
    """ヘルスチェックの応答を返す。

    Args:
        probe: 保存データの読み書きを確かめるプローブ。
        startup_errors: 起動時に読み込めなかった項目の名前の一覧（要件 24.6）。

    Returns:
        正常なら 200、保存データを読み書きできない、または起動時の読み込みに失敗していれば 503。
    """
    if startup_errors:
        # 名前はログにだけ出す。認証なしの応答には含めない。
        logger.error(
            "起動時に必要な項目を読み込めなかったため、ヘルスチェックで異常を返す: %s",
            ", ".join(startup_errors),
        )
        return ApiResponse(status=503, body=_body(STATUS_UNAVAILABLE))
    try:
        healthy = probe.check()
    except Exception:
        # 例外の内容に保存データや設定が含まれうるので、種類だけ記録して応答には出さない。
        logger.exception("ヘルスチェックのプローブが失敗した")
        healthy = False
    if not healthy:
        return ApiResponse(status=503, body=_body(STATUS_UNAVAILABLE))
    return ApiResponse(status=200, body=_body(STATUS_OK))
