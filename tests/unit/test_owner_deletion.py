"""Owner_ID 単位のデータ削除の受付（要件 21.6、21.7、21.9）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from message_api.api.dispatcher import CallerContext
from message_api.app.owner_deletion import delete_owner_data

NOW = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)
CALLER = CallerContext(api_client_id="client")


class FakeRepo:
    """mark_owner_deleted の呼び出しを記録するフェイク。"""

    def __init__(self, marked: int) -> None:
        self.marked = marked
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def mark_owner_deleted(self, client_id: str, owner_id: str, **kwargs: Any) -> int:
        self.calls.append((client_id, owner_id, kwargs))
        return self.marked


def test_受付時点までのデータを論理削除し_202_を返す() -> None:
    repo = FakeRepo(marked=3)
    response = delete_owner_data(repo, CALLER, "owner-1", clock=lambda: NOW)  # type: ignore[arg-type]
    assert response.status == 202
    assert response.body == {"owner_id": "owner-1", "accepted_at": NOW.isoformat()}
    assert repo.calls == [("client", "owner-1", {"deleted_at": NOW, "as_of": NOW})]


def test_対象のデータがなくてもデータがある場合と同じ応答になる() -> None:
    with_data = delete_owner_data(FakeRepo(5), CALLER, "o", clock=lambda: NOW)  # type: ignore[arg-type]
    without_data = delete_owner_data(FakeRepo(0), CALLER, "o", clock=lambda: NOW)  # type: ignore[arg-type]
    assert with_data == without_data
