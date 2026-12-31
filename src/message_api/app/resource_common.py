"""リソース（Project・Event・Info・Document）のユースケースが共有する部品。

応答の日時の書式、404 の ApiError、repository の例外から ApiError への変換、一覧の応答の形を置く。
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from message_api.app.ports import (
    ConcurrentUpdateError,
    InvalidCursorError,
    LimitExceededError,
    Page,
    StorageUnavailableError,
)
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_utc(value: datetime) -> str:
    """時刻を UTC の ISO 8601（``2026-05-01T09:30:00.123456Z``）にする。"""
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def format_offset(value: datetime | None) -> str | None:
    """利用者が渡した日時を、渡したオフセットのまま ISO 8601 にする。"""
    return None if value is None else value.isoformat()


def not_found(what: str) -> ApiError:
    """存在しない・削除済み・別の Owner のどれも同じ 404 にする（理由を区別させない）。"""
    return ApiError(build_error(ErrorCode.NOT_FOUND, f"指定された {what} は見つかりません。"))


def invalid_request(field: str, reason: str) -> ApiError:
    return ApiError(
        build_error(
            ErrorCode.INVALID_REQUEST,
            "リクエストに 1 件の問題があります。errors に項目と理由を示します",
            errors=(ErrorItem(field=field, reason=reason),),
        )
    )


@contextmanager
def translate_repository_errors() -> Iterator[None]:
    """repository の例外を、共通のエラー形式の ApiError にする。"""
    try:
        yield
    except LimitExceededError:
        raise ApiError(
            build_error(ErrorCode.RESOURCE_LIMIT_EXCEEDED, "登録できる件数の上限に達しています。")
        ) from None
    except ConcurrentUpdateError:
        raise ApiError(
            build_error(
                ErrorCode.CONCURRENT_UPDATE,
                "同時の更新が競合しました。取得し直して、もう一度試してください。",
            )
        ) from None
    except InvalidCursorError:
        raise invalid_request("cursor", "cursor が正しくありません") from None
    except StorageUnavailableError:
        raise ApiError(
            build_error(ErrorCode.SERVICE_UNAVAILABLE, "サービスを一時的に利用できません")
        ) from None


def page_body[T](page: Page[T], view: Callable[[T], dict[str, Any]]) -> dict[str, Any]:
    """一覧の応答（``items`` と、次のページがあるときだけ ``next_cursor``）を作る。"""
    body: dict[str, Any] = {"items": [view(item) for item in page.items]}
    if page.next_cursor is not None:
        body["next_cursor"] = page.next_cursor
    return body


def items_body[T](items: Sequence[T], view: Callable[[T], dict[str, Any]]) -> dict[str, Any]:
    """ページングしない一覧（Info、Document）の応答。"""
    return {"items": [view(item) for item in items]}
