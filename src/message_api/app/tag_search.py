"""Tag による Event の検索（``GET /v1/events``。Owner 内のすべての Project が対象）。

Project の一覧と、Project 内の Event の一覧にも ``tag`` を指定できる（それぞれ ``projects.py``、
``events.py``）。Tag の正規化と個数の検査は、API 層の ``validate_list_query`` が行う。
"""

from __future__ import annotations

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation_resources import ListQuery
from message_api.app.events import event_view
from message_api.app.ports import ProjectRepository
from message_api.app.resource_common import page_body, translate_repository_errors
from message_api.domain.models import Scope


def search_events(repo: ProjectRepository, scope: Scope, query: ListQuery) -> ApiResponse:
    """Owner 内の Event を、``tag`` のすべてを持つものに絞って返す。"""
    with translate_repository_errors():
        page = repo.search_events(scope, query.tags, query.limit, query.cursor)
    return ApiResponse(status=200, body=page_body(page, event_view))
