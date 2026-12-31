"""Project の作成・一覧・取得・更新・削除のユースケース。

AWS には依存せず、ProjectRepository と時刻を注入して使う。Tag の正規化は検証（API 層）で済んで
いるものとして受け取る。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation_resources import ListQuery, ProjectCreate, ProjectUpdate
from message_api.app.ports import ProjectRepository
from message_api.app.resource_common import (
    format_utc,
    not_found,
    page_body,
    translate_repository_errors,
    utc_now,
)
from message_api.domain.models import InfoItem, Project, Scope
from message_api.domain.resource_ids import new_project_id

_WHAT = "Project"


def project_view(project: Project) -> dict[str, Any]:
    """Project の応答の形。"""
    return {
        "project_id": project.project_id,
        "name": project.name,
        "tags": list(project.tags),
        "created_at": format_utc(project.created_at),
        "updated_at": format_utc(project.updated_at),
    }


def create_project(
    repo: ProjectRepository,
    scope: Scope,
    request: ProjectCreate,
    *,
    clock: Callable[[], datetime] = utc_now,
    new_id: Callable[[], str] = new_project_id,
) -> ApiResponse:
    """``POST /v1/projects``。Tag と最初の Info も同時に登録する。201。"""
    now = clock()
    project = Project(new_id(), request.name, request.tags, 1, now, now)
    info = [InfoItem(key, value, now, now) for key, value in request.info]
    with translate_repository_errors():
        repo.create_project(scope, project, info)
    return ApiResponse(status=201, body=project_view(project))


def list_projects(repo: ProjectRepository, scope: Scope, query: ListQuery) -> ApiResponse:
    """``GET /v1/projects``。新しい順。``tag`` があれば AND で絞り込む。"""
    with translate_repository_errors():
        page = repo.list_projects(scope, query.tags, query.limit, query.cursor)
    return ApiResponse(status=200, body=page_body(page, project_view))


def get_project(repo: ProjectRepository, scope: Scope, project_id: str) -> ApiResponse:
    project = repo.get_project(scope, project_id)
    if project is None:
        raise not_found(_WHAT)
    return ApiResponse(status=200, body=project_view(project))


def update_project(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    request: ProjectUpdate,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    """``PATCH /v1/projects/{project_id}``。渡した項目だけを更新する。"""
    with translate_repository_errors():
        project = repo.update_project(scope, project_id, request.name, request.tags, clock())
    if project is None:
        raise not_found(_WHAT)
    return ApiResponse(status=200, body=project_view(project))


def delete_project(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    """``DELETE /v1/projects/{project_id}``。論理削除。204。"""
    if not repo.delete_project(scope, project_id, clock()):
        raise not_found(_WHAT)
    return ApiResponse(status=204, body={})
