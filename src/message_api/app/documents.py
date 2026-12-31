"""Document の作成・一覧・取得・更新・削除のユースケース。

持ち主は ``Target``（Project、または Event）で表し、Project と Event で同じ規則で動く。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation_resources import DocumentCreate, DocumentUpdate
from message_api.app.ports import ProjectRepository
from message_api.app.resource_common import (
    format_utc,
    items_body,
    not_found,
    translate_repository_errors,
    utc_now,
)
from message_api.domain.models import Document, Scope, Target
from message_api.domain.resource_ids import new_document_id

_WHAT = "Document"


def document_view(document: Document) -> dict[str, Any]:
    """Document の応答の形（本文つき）。"""
    return {
        "document_id": document.document_id,
        "title": document.title,
        "body": document.body,
        "created_at": format_utc(document.created_at),
        "updated_at": format_utc(document.updated_at),
    }


def document_summary_view(document: Document) -> dict[str, Any]:
    """一覧の各件の形。``body`` の代わりに ``body_length``（コードポイント数）を返す。"""
    view = document_view(document)
    del view["body"]
    view["body_length"] = len(document.body)
    return view


def _owner_what(target: Target) -> str:
    return "Event" if target.event_id is not None else "Project"


def create_document(
    repo: ProjectRepository,
    scope: Scope,
    target: Target,
    request: DocumentCreate,
    *,
    clock: Callable[[], datetime] = utc_now,
    new_id: Callable[[], str] = new_document_id,
) -> ApiResponse:
    """作成。持ち主がなければ 404、件数の上限なら 422。201。"""
    now = clock()
    document = Document(new_id(), request.title, request.body, now, now)
    with translate_repository_errors():
        created = repo.create_document(scope, target, document)
    if not created:
        raise not_found(_owner_what(target))
    return ApiResponse(status=201, body=document_view(document))


def list_documents(repo: ProjectRepository, scope: Scope, target: Target) -> ApiResponse:
    """作成の古い順。各件は ``body`` を含めず ``body_length`` を含める。"""
    documents = repo.list_documents(scope, target)
    if documents is None:
        raise not_found(_owner_what(target))
    return ApiResponse(status=200, body=items_body(documents, document_summary_view))


def get_document(
    repo: ProjectRepository, scope: Scope, target: Target, document_id: str
) -> ApiResponse:
    document = repo.get_document(scope, target, document_id)
    if document is None:
        raise not_found(_WHAT)
    return ApiResponse(status=200, body=document_view(document))


def update_document(
    repo: ProjectRepository,
    scope: Scope,
    target: Target,
    document_id: str,
    request: DocumentUpdate,
    *,
    clock: Callable[[], datetime] = utc_now,
) -> ApiResponse:
    document = repo.update_document(
        scope, target, document_id, request.title, request.body, clock()
    )
    if document is None:
        raise not_found(_WHAT)
    return ApiResponse(status=200, body=document_view(document))


def delete_document(
    repo: ProjectRepository, scope: Scope, target: Target, document_id: str
) -> ApiResponse:
    if not repo.delete_document(scope, target, document_id):
        raise not_found(_WHAT)
    return ApiResponse(status=204, body={})
