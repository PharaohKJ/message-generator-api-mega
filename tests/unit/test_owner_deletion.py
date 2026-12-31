"""Owner_ID 単位のデータ削除の受付（要件 21.6、21.7、21.9）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from message_api.app.owner_deletion import delete_owner_data
from message_api.domain.models import Scope

NOW = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)
SCOPE = Scope("client", "owner-1")


class FakeRepo:
    """mark_owner_deleted の呼び出しを記録するフェイク。"""

    def __init__(self, marked: int) -> None:
        self.marked = marked
        self.calls: list[tuple[Scope, datetime]] = []

    def mark_owner_deleted(self, scope: Scope, deleted_at: datetime) -> int:
        self.calls.append((scope, deleted_at))
        return self.marked


def _delete(repo: FakeRepo) -> Any:
    return delete_owner_data(repo, SCOPE, clock=lambda: NOW)  # type: ignore[arg-type]


def test_受付時点までの_project_を論理削除し_202_を返す() -> None:
    repo = FakeRepo(marked=3)
    response = _delete(repo)
    assert response.status == 202
    assert response.body == {"owner_id": "owner-1", "accepted_at": NOW.isoformat()}
    assert repo.calls == [(SCOPE, NOW)]


def test_対象のデータがなくてもデータがある場合と同じ応答になる() -> None:
    assert _delete(FakeRepo(5)) == _delete(FakeRepo(0))
