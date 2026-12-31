"""リソースのユースケースの、repository の例外の変換と応答の形のテスト。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.api.validation_resources import ListQuery, ProjectUpdate
from message_api.app import projects
from message_api.app.ports import ConcurrentUpdateError, InvalidCursorError, LimitExceededError
from message_api.app.resource_common import format_utc
from message_api.domain.errors import ApiError
from message_api.domain.models import Scope

SCOPE = Scope("client-1", "owner-1")
NOW = datetime(2026, 5, 1, 9, 30, 0, 123456, tzinfo=UTC)


class Raising:
    """どの呼び出しでも、決めた例外を送出する repository。"""

    def __init__(self, error: Exception) -> None:
        self.error = error

    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise self.error

        return fail


def test_時刻は_utc_のマイクロ秒つき_z_形式で返す() -> None:
    assert format_utc(NOW) == "2026-05-01T09:30:00.123456Z"
    assert format_utc(datetime(2026, 5, 1, 9, 0, tzinfo=UTC)) == "2026-05-01T09:00:00.000000Z"


@pytest.mark.parametrize(
    ("error", "status", "code", "retryable"),
    [
        (ConcurrentUpdateError(), 409, "concurrent_update", True),
        (LimitExceededError(), 422, "resource_limit_exceeded", False),
        (InvalidCursorError(), 400, "invalid_request", False),
    ],
)
def test_repository_の例外は共通のエラーになる(
    error: Exception, status: int, code: str, retryable: bool
) -> None:
    repo = Raising(error)
    calls = (
        lambda: projects.update_project(repo, SCOPE, "p", ProjectUpdate(name="x")),  # type: ignore[arg-type]
        lambda: projects.list_projects(repo, SCOPE, ListQuery()),  # type: ignore[arg-type]
    )
    for call in calls:
        if isinstance(error, ConcurrentUpdateError | LimitExceededError) and call is calls[1]:
            continue
        with pytest.raises(ApiError) as excinfo:
            call()
        assert excinfo.value.http_status == status
        assert excinfo.value.error.error_code.value == code
        assert excinfo.value.error.retryable is retryable
