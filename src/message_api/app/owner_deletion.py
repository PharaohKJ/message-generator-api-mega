"""Owner_ID 単位のデータ削除の受付（DELETE /v1/owners/{owner_id}、要件 21.6、21.7、21.9）。

受付の時点で、呼び出し元の API_Client と Owner_ID の組に属する Generation_Job と Candidate に
論理削除の印（deleted_at）を立てる。印を立てたデータは、取得・検索・参照・比較対象の選択から
存在しないものとして除外される（要件 21.7）。物理削除は削除ワーカーが受付から 24 時間以内に行う
（要件 21.6）。AWS には依存せず、JobRepository と時刻を注入して使う。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from message_api.api.dispatcher import ApiResponse, CallerContext
from message_api.app.ports import JobRepository


def _utc_now() -> datetime:
    return datetime.now(UTC)


def delete_owner_data(
    repo: JobRepository,
    caller: CallerContext,
    owner_id: str,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> ApiResponse:
    """DELETE /v1/owners/{owner_id} のユースケース。

    受付の時点（``accepted_at``）までに作成された Job と Candidate（queued・processing の
    Job を含む）に論理削除の印を立て、HTTP 202 を返す。対象のデータがなくても、データが
    ある場合と同じ形の応答を返す（要件 21.9）。応答には印を付けた件数を含めない。
    件数を含めると、Owner_ID にデータがあるかどうかが応答から分かってしまうため。

    Returns:
        HTTP 202 と ``owner_id``・``accepted_at`` を持つ ApiResponse。
    """
    accepted_at = clock()
    repo.mark_owner_deleted(
        caller.api_client_id,
        owner_id,
        deleted_at=accepted_at,
        as_of=accepted_at,
    )
    return ApiResponse(
        status=202,
        body={"owner_id": owner_id, "accepted_at": accepted_at.isoformat()},
    )
