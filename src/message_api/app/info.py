"""Info（key と value）の一覧・取得・登録・削除のユースケース。

持ち主は ``Target``（Project、または Event）で表し、Project と Event で同じ規則で動く。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from message_api.api.dispatcher import ApiResponse
from message_api.app.ports import ProjectRepository
from message_api.app.resource_common import (
    format_utc,
    items_body,
    not_found,
    translate_repository_errors,
    utc_now,
)
from message_api.domain.models import InfoItem, Scope, Target

_WHAT = "Info"


def info_view(item: InfoItem) -> dict[str, Any]:
    """Info の応答の形。"""
    return {
        "key": item.key,
        "value": item.value,
        "created_at": format_utc(item.created_at),
        "updated_at": format_utc(item.updated_at),
    }


def _owner_what(target: Target) -> str:
    return "Event" if target.event_id is not None else "Project"


def list_info(repo: ProjectRepository, scope: Scope, target: Target) -> ApiResponse:
    """key の昇順ですべて返す。持ち主がなければ 404。"""
    items = repo.list_info(scope, target)
    if items is None:
        raise not_found(_owner_what(target))
    return ApiResponse(status=200, body=items_body(items, info_view))


def get_info(repo: ProjectRepository, scope: Scope, target: Target, key: str) -> ApiResponse:
    item = repo.get_info(scope, target, key)
    if item is None:
        raise not_found(_WHAT)
    return ApiResponse(status=200, body=info_view(item))


def put_info(
    repo: ProjectRepository,
    scope: Scope,
    target: Target,
    key: str,
    value: str,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    """登録（upsert）。新規なら 201、上書きなら 200。持ち主がなければ 404。"""
    with translate_repository_errors():
        result = repo.put_info(scope, target, key, value, clock())
    if result is None:
        raise not_found(_owner_what(target))
    item, created = result
    return ApiResponse(status=201 if created else 200, body=info_view(item))


def delete_info(repo: ProjectRepository, scope: Scope, target: Target, key: str) -> ApiResponse:
    if not repo.delete_info(scope, target, key):
        raise not_found(_WHAT)
    return ApiResponse(status=204, body={})
