"""Event の作成・一覧・取得・更新・削除のユースケース。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation_resources import EventCreate, EventUpdate, ListQuery
from message_api.app.ports import ProjectRepository
from message_api.app.resource_common import (
    format_offset,
    format_utc,
    invalid_request,
    not_found,
    page_body,
    translate_repository_errors,
    utc_now,
)
from message_api.domain.models import Event, InfoItem, Scope
from message_api.domain.resource_ids import new_event_id

_WHAT_EVENT = "Event"
_WHAT_PROJECT = "Project"


def event_view(event: Event) -> dict[str, Any]:
    """Event の応答の形。``starts_at`` と ``ends_at`` は、渡されたオフセットのまま返す。"""
    return {
        "event_id": event.event_id,
        "project_id": event.project_id,
        "name": event.name,
        "starts_at": format_offset(event.starts_at),
        "ends_at": format_offset(event.ends_at),
        "tags": list(event.tags),
        "created_at": format_utc(event.created_at),
        "updated_at": format_utc(event.updated_at),
    }


def create_event(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    request: EventCreate,
    *,
    clock: Callable[[], datetime] = utc_now,
    new_id: Callable[[], str] = new_event_id,
) -> ApiResponse:
    """``POST /v1/projects/{project_id}/events``。Project がなければ 404。201。"""
    now = clock()
    event = Event(
        new_id(),
        project_id,
        request.name,
        request.starts_at,
        request.ends_at,
        request.tags,
        1,
        now,
        now,
    )
    info = [InfoItem(key, value, now, now) for key, value in request.info]
    with translate_repository_errors():
        created = repo.create_event(scope, event, info)
    if not created:
        raise not_found(_WHAT_PROJECT)
    return ApiResponse(status=201, body=event_view(event))


def list_events(
    repo: ProjectRepository, scope: Scope, project_id: str, query: ListQuery
) -> ApiResponse:
    """``GET /v1/projects/{project_id}/events``。新しい順。``tag`` で絞り込める。"""
    with translate_repository_errors():
        page = repo.list_events(scope, project_id, query.tags, query.limit, query.cursor)
    if page is None:
        raise not_found(_WHAT_PROJECT)
    return ApiResponse(status=200, body=page_body(page, event_view))


def get_event(repo: ProjectRepository, scope: Scope, project_id: str, event_id: str) -> ApiResponse:
    event = repo.get_event(scope, project_id, event_id)
    if event is None:
        raise not_found(_WHAT_EVENT)
    return ApiResponse(status=200, body=event_view(event))


def update_event(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    event_id: str,
    request: EventUpdate,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    """``PATCH .../events/{event_id}``。渡した項目だけを更新する。

    ``starts_at`` と ``ends_at`` の片方だけを渡したときは、保存済みの値との組で前後を検査する。
    """
    changes = request.changes
    if ("starts_at" in changes) != ("ends_at" in changes):
        current = repo.get_event(scope, project_id, event_id)
        if current is None:
            raise not_found(_WHAT_EVENT)
        starts_at = changes["starts_at"] if "starts_at" in changes else current.starts_at
        ends_at = changes["ends_at"] if "ends_at" in changes else current.ends_at
        if starts_at is not None and ends_at is not None and ends_at < starts_at:
            raise invalid_request("ends_at", "starts_at 以降の日時でなければなりません")
    with translate_repository_errors():
        event = repo.update_event(scope, project_id, event_id, changes, clock())
    if event is None:
        raise not_found(_WHAT_EVENT)
    return ApiResponse(status=200, body=event_view(event))


def delete_event(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    event_id: str,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    """``DELETE .../events/{event_id}``。論理削除。204。"""
    if not repo.delete_event(scope, project_id, event_id, clock()):
        raise not_found(_WHAT_EVENT)
    return ApiResponse(status=204, body={})
