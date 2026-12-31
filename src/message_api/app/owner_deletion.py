"""Owner_ID 単位のデータ削除の受付（DELETE /v1/owners/{owner_id}、要件 21.6、21.7、21.9）。

受付の時点で、呼び出し元の API_Client と Owner_ID の組に属する Project の根に論理削除の印
（deleted_at）を立てる。配下（Event、Info、Document、Generation_Job、Candidate）はすべて
Project の根の確認を経由しないと届かないので、受付の時点から存在しないものとして見えなくなる
（要件 21.7）。物理削除は削除ワーカーが受付から 24 時間以内に行う（要件 21.6）。
AWS には依存せず、ProjectRepository と時刻を注入して使う。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from message_api.api.dispatcher import ApiResponse
from message_api.app.ports import ProjectRepository
from message_api.domain.models import Scope


def _utc_now() -> datetime:
    return datetime.now(UTC)


def delete_owner_data(
    repo: ProjectRepository,
    scope: Scope,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> ApiResponse:
    """DELETE /v1/owners/{owner_id} のユースケース。

    受付の時点（``accepted_at``）までに作成された Project に論理削除の印を立て、HTTP 202 を
    返す。対象のデータがなくても、データがある場合と同じ形の応答を返す（要件 21.9）。応答には
    印を付けた件数を含めない。件数を含めると、Owner_ID にデータがあるかどうかが応答から
    分かってしまうため。

    Returns:
        HTTP 202 と ``owner_id``・``accepted_at`` を持つ ApiResponse。
    """
    accepted_at = clock()
    repo.mark_owner_deleted(scope, accepted_at)
    return ApiResponse(
        status=202,
        body={"owner_id": scope.owner_id, "accepted_at": accepted_at.isoformat()},
    )
