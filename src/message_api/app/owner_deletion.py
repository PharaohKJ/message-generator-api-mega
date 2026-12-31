"""Owner_ID 単位のデータ削除の受付（DELETE /v1/owners/{owner_id}、要件 21.6、21.7、21.9）。

受付の時点で、呼び出し元の API_Client と Owner_ID の組に属する Project の根に論理削除の印
（deleted_at）を立てる。配下（Event、Info、Document、Generation_Job、Candidate）はすべて
Project の根の確認を経由しないと届かないので、受付の時点から存在しないものとして見えなくなる
（要件 21.7）。物理削除は削除ワーカーが受付から 24 時間以内に行う（要件 21.6）。
印を付け終える前に止めたとき（Lambda の残り時間が 5 秒を切った、同時の書き込みとの競合が
続いた）は 503 service_unavailable（retryable=true）を返す。付けた印は残るので、再送すると
残りに印を付ける（design「操作ごとの DynamoDB の処理」の Owner の削除）。
AWS には依存せず、ProjectRepository と時刻を注入して使う。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from message_api.api.dispatcher import ApiResponse
from message_api.app.ports import IncompleteDeletionError, ProjectRepository
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import Scope

logger = logging.getLogger(__name__)

# Lambda の残り時間がこれを下回ったら、次のトランザクションの前に止める（ミリ秒）
STOP_MARGIN_MS = 5_000


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _stop_when_short(remaining_time_ms: Callable[[], int]) -> Callable[[], bool]:
    """残り時間が ``STOP_MARGIN_MS`` を下回ったら真を返す関数を作る。"""
    return lambda: remaining_time_ms() < STOP_MARGIN_MS


def delete_owner_data(
    repo: ProjectRepository,
    scope: Scope,
    *,
    clock: Callable[[], datetime] = _utc_now,
    remaining_time_ms: Callable[[], int] | None = None,
) -> ApiResponse:
    """DELETE /v1/owners/{owner_id} のユースケース。

    受付の時点（``accepted_at``）までに作成された Project に論理削除の印を立て、HTTP 202 を
    返す。対象のデータがなくても、データがある場合と同じ形の応答を返す（要件 21.9）。応答には
    印を付けた件数を含めない。件数を含めると、Owner_ID にデータがあるかどうかが応答から
    分かってしまうため。

    Args:
        remaining_time_ms: Lambda の残り時間（ミリ秒）を返す関数。``STOP_MARGIN_MS`` を
            下回ったら止める。None なら時間では止めない。

    Returns:
        HTTP 202 と ``owner_id``・``accepted_at`` を持つ ApiResponse。

    Raises:
        ApiError: 印を付け終える前に止めたとき（503 service_unavailable、retryable=true）。
    """
    accepted_at = clock()
    should_stop = None if remaining_time_ms is None else _stop_when_short(remaining_time_ms)
    try:
        repo.mark_owner_deleted(scope, accepted_at, should_stop=should_stop)
    except IncompleteDeletionError as error:
        logger.error(
            "Owner の削除で、印を付け終える前に止めた: marked=%d remaining=%d",
            error.marked,
            error.remaining,
        )
        raise ApiError(
            build_error(
                ErrorCode.SERVICE_UNAVAILABLE,
                "削除の受付を完了できませんでした。同じ要求をもう一度送ってください。",
            )
        ) from error
    return ApiResponse(
        status=202,
        body={"owner_id": scope.owner_id, "accepted_at": accepted_at.isoformat()},
    )
