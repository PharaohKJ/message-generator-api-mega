"""Owner_ID 単位のデータ削除の受付（要件 21.6、21.7、21.9）の単体テスト。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.app.owner_deletion import STOP_MARGIN_MS, delete_owner_data
from message_api.app.ports import IncompleteDeletionError
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError
from message_api.domain.models import Scope

NOW = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)
SCOPE = Scope("client", "owner-1")


class FakeRepo:
    """mark_owner_deleted の呼び出しを記録するフェイク。

    ``should_stop`` が真を返すか、``error`` があれば、印を付け終える前に止めたものとして送出する。
    """

    def __init__(self, marked: int, error: IncompleteDeletionError | None = None) -> None:
        self.marked = marked
        self.error = error
        self.calls: list[tuple[Scope, datetime]] = []
        self.should_stop: Callable[[], bool] | None = None

    def mark_owner_deleted(
        self,
        scope: Scope,
        deleted_at: datetime,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        self.calls.append((scope, deleted_at))
        self.should_stop = should_stop
        if self.error is not None:
            raise self.error
        if should_stop is not None and should_stop():
            raise IncompleteDeletionError(0, self.marked)
        return self.marked


def _delete(repo: FakeRepo, **kwargs: Any) -> Any:
    return delete_owner_data(repo, SCOPE, clock=lambda: NOW, **kwargs)  # type: ignore[arg-type]


def test_受付時点までの_project_を論理削除し_202_を返す() -> None:
    repo = FakeRepo(marked=3)
    response = _delete(repo)
    assert response.status == 202
    assert response.body == {"owner_id": "owner-1", "accepted_at": NOW.isoformat()}
    assert repo.calls == [(SCOPE, NOW)]
    assert repo.should_stop is None  # 残り時間を渡さなければ、時間では止めない


def test_対象のデータがなくてもデータがある場合と同じ応答になる() -> None:
    assert _delete(FakeRepo(5)) == _delete(FakeRepo(0))


def test_残り時間が_5_秒を切ったら止める判定を渡す() -> None:
    remaining = {"ms": STOP_MARGIN_MS}
    repo = FakeRepo(marked=3)
    assert _delete(repo, remaining_time_ms=lambda: remaining["ms"]).status == 202
    assert repo.should_stop is not None
    assert repo.should_stop() is False
    remaining["ms"] = STOP_MARGIN_MS - 1
    assert repo.should_stop() is True


def test_残り時間が足りなければ_503_service_unavailable() -> None:
    with pytest.raises(ApiError) as caught:
        _delete(FakeRepo(marked=3), remaining_time_ms=lambda: STOP_MARGIN_MS - 1)
    assert caught.value.http_status == 503
    assert caught.value.error.error_code is ErrorCode.SERVICE_UNAVAILABLE
    assert caught.value.error.retryable is True


def test_印を付け終える前に止めたら_503_を返しログに件数を残す(
    caplog: pytest.LogCaptureFixture,
) -> None:
    repo = FakeRepo(marked=0, error=IncompleteDeletionError(100, 50))
    with caplog.at_level("ERROR"), pytest.raises(ApiError) as caught:
        _delete(repo)
    assert caught.value.http_status == 503
    assert caught.value.error.retryable is True
    assert "marked=100 remaining=50" in caplog.text
