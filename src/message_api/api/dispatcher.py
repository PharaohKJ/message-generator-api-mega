"""API 層からユースケース層を呼ぶ口（Dispatcher）。

API 層（``app.py``）は、認証済みの呼び出し元の情報（``CallerContext``）と、検証済みのリクエスト
オブジェクトを Dispatcher に渡し、Dispatcher が返す ``ApiResponse`` を HTTP の応答にする。
ユースケース層（後続タスク）がこの Protocol を実装して差し込む。

Dispatcher の各メソッドは、成功の応答（200、202 など）を ``ApiResponse`` で返す。
エラーは ``ApiError`` を送出する。API 層が共通のエラー形式に変換する。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NoReturn, Protocol

from message_api.api.validation import GenerationRequest, RegenerationRequest, ValidationContext
from message_api.api.validation_resources import (
    DocumentCreate,
    DocumentUpdate,
    EventCreate,
    EventUpdate,
    ListQuery,
    ProjectCreate,
    ProjectUpdate,
)
from message_api.domain.models import Target


@dataclass(frozen=True)
class CallerContext:
    """オーソライザーが渡した呼び出し元の情報（``requestContext.authorizer``）。

    Attributes:
        api_client_id: API_Client の識別子。
        allowed_operations: 運用者が許可した操作の集合。許可の判定は API Gateway と
            オーソライザーの担当。API 層は、ルートの操作がこの集合にないときに 403 にする
            （``route_support.observed``。オーソライザーのキャッシュが経路をまたいだときの備え）。
        retention_days: API_Client の保持期間（日）。オーソライザーの context にあるときだけ持つ。
        daily_job_limit: 1 日あたりの作成数の上限。オーソライザーの context にあるときだけ持つ。
    """

    api_client_id: str
    allowed_operations: frozenset[str] = frozenset()
    retention_days: int | None = None
    daily_job_limit: int | None = None


@dataclass(frozen=True)
class ApiResponse:
    """ユースケース層が返す成功の応答。body は JSON 互換の辞書。"""

    status: int
    body: Mapping[str, Any]
    headers: Mapping[str, str] = field(default_factory=dict)


class NotConnectedError(Exception):
    """ユースケース層に未接続の操作が呼ばれたことを示す。API 層は 501 に変換する。"""

    def __init__(self, operation: str) -> None:
        super().__init__(f"操作 {operation} はまだ接続されていません")
        self.operation = operation


class Dispatcher(Protocol):
    """ユースケース層への呼び出し口。操作ごとに 1 つのメソッドを持つ。"""

    def validation_context(self, caller: CallerContext) -> ValidationContext:
        """入力の検証に使う Platform の一覧と Style_Parameters の選択肢を返す。"""
        ...

    def health(self) -> ApiResponse:
        """GET /health。認証は不要で、caller は渡さない。"""
        ...

    def list_platforms(self, caller: CallerContext) -> ApiResponse:
        """GET /v1/platforms。"""
        ...

    def list_style_presets(self, caller: CallerContext) -> ApiResponse:
        """GET /v1/style-presets。"""
        ...

    def create_generation_job(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        idempotency_key: str | None,
        request: GenerationRequest,
    ) -> ApiResponse:
        """POST /v1/projects/{project_id}/generation-jobs。検証済みの生成・校正の依頼を受ける。"""
        ...

    def get_generation_job(
        self, caller: CallerContext, owner_id: str, project_id: str, job_id: str
    ) -> ApiResponse:
        """GET /v1/projects/{project_id}/generation-jobs/{job_id}。"""
        ...

    def create_regeneration(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        job_id: str,
        idempotency_key: str | None,
        request: RegenerationRequest,
    ) -> ApiResponse:
        """POST /v1/projects/{project_id}/generation-jobs/{job_id}/regenerations。"""
        ...

    def search_candidates(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        query: Mapping[str, Sequence[str]],
    ) -> ApiResponse:
        """GET /v1/projects/{project_id}/candidates。クエリパラメータは未検証のまま渡す。"""
        ...

    def get_candidate(
        self, caller: CallerContext, owner_id: str, project_id: str, candidate_id: str
    ) -> ApiResponse:
        """GET /v1/projects/{project_id}/candidates/{candidate_id}。"""
        ...

    def delete_owner(
        self,
        caller: CallerContext,
        owner_id: str,
        *,
        remaining_time_ms: Callable[[], int] | None = None,
    ) -> ApiResponse:
        """DELETE /v1/owners/{owner_id}。``remaining_time_ms`` は Lambda の残り時間（ミリ秒）。"""
        ...

    # ---- リソース（Project・Event・Info・Document・Tag 検索）----
    # ``owner_id`` は検証済み。Info と Document の ``target`` は持ち主（Project、または Event）。

    def create_project(
        self, caller: CallerContext, owner_id: str, request: ProjectCreate
    ) -> ApiResponse:
        """POST /v1/projects。"""
        ...

    def list_projects(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        """GET /v1/projects。"""
        ...

    def get_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        """GET /v1/projects/{project_id}。"""
        ...

    def update_project(
        self, caller: CallerContext, owner_id: str, project_id: str, request: ProjectUpdate
    ) -> ApiResponse:
        """PATCH /v1/projects/{project_id}。"""
        ...

    def delete_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        """DELETE /v1/projects/{project_id}。"""
        ...

    def create_event(
        self, caller: CallerContext, owner_id: str, project_id: str, request: EventCreate
    ) -> ApiResponse:
        """POST /v1/projects/{project_id}/events。"""
        ...

    def list_events(
        self, caller: CallerContext, owner_id: str, project_id: str, query: ListQuery
    ) -> ApiResponse:
        """GET /v1/projects/{project_id}/events。"""
        ...

    def search_events(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        """GET /v1/events（Owner 内の Tag 検索）。"""
        ...

    def get_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        """GET /v1/projects/{project_id}/events/{event_id}。"""
        ...

    def update_event(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        event_id: str,
        request: EventUpdate,
    ) -> ApiResponse:
        """PATCH /v1/projects/{project_id}/events/{event_id}。"""
        ...

    def delete_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        """DELETE /v1/projects/{project_id}/events/{event_id}。"""
        ...

    def list_info(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        """GET .../info。"""
        ...

    def get_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        """GET .../info/{key}。"""
        ...

    def put_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str, value: str
    ) -> ApiResponse:
        """PUT .../info/{key}。"""
        ...

    def delete_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        """DELETE .../info/{key}。"""
        ...

    def create_document(
        self, caller: CallerContext, owner_id: str, target: Target, request: DocumentCreate
    ) -> ApiResponse:
        """POST .../documents。"""
        ...

    def list_documents(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        """GET .../documents。"""
        ...

    def get_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        """GET .../documents/{document_id}。"""
        ...

    def update_document(
        self,
        caller: CallerContext,
        owner_id: str,
        target: Target,
        document_id: str,
        request: DocumentUpdate,
    ) -> ApiResponse:
        """PATCH .../documents/{document_id}。"""
        ...

    def delete_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        """DELETE .../documents/{document_id}。"""
        ...


class UnconnectedDispatcher:
    """ユースケース層が未接続の間に使う Dispatcher。すべての操作が NotConnectedError になる。"""

    def _not_connected(self, operation: str) -> NoReturn:
        raise NotConnectedError(operation)

    def validation_context(self, caller: CallerContext) -> ValidationContext:
        self._not_connected("validation_context")

    def health(self) -> ApiResponse:
        self._not_connected("health")

    def list_platforms(self, caller: CallerContext) -> ApiResponse:
        self._not_connected("list_platforms")

    def list_style_presets(self, caller: CallerContext) -> ApiResponse:
        self._not_connected("list_style_presets")

    def create_generation_job(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        idempotency_key: str | None,
        request: GenerationRequest,
    ) -> ApiResponse:
        self._not_connected("create_generation_job")

    def get_generation_job(
        self, caller: CallerContext, owner_id: str, project_id: str, job_id: str
    ) -> ApiResponse:
        self._not_connected("get_generation_job")

    def create_regeneration(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        job_id: str,
        idempotency_key: str | None,
        request: RegenerationRequest,
    ) -> ApiResponse:
        self._not_connected("create_regeneration")

    def search_candidates(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        query: Mapping[str, Sequence[str]],
    ) -> ApiResponse:
        self._not_connected("search_candidates")

    def get_candidate(
        self, caller: CallerContext, owner_id: str, project_id: str, candidate_id: str
    ) -> ApiResponse:
        self._not_connected("get_candidate")

    def delete_owner(
        self,
        caller: CallerContext,
        owner_id: str,
        *,
        remaining_time_ms: Callable[[], int] | None = None,
    ) -> ApiResponse:
        self._not_connected("delete_owner")

    def create_project(
        self, caller: CallerContext, owner_id: str, request: ProjectCreate
    ) -> ApiResponse:
        self._not_connected("create_project")

    def list_projects(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        self._not_connected("list_projects")

    def get_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        self._not_connected("get_project")

    def update_project(
        self, caller: CallerContext, owner_id: str, project_id: str, request: ProjectUpdate
    ) -> ApiResponse:
        self._not_connected("update_project")

    def delete_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        self._not_connected("delete_project")

    def create_event(
        self, caller: CallerContext, owner_id: str, project_id: str, request: EventCreate
    ) -> ApiResponse:
        self._not_connected("create_event")

    def list_events(
        self, caller: CallerContext, owner_id: str, project_id: str, query: ListQuery
    ) -> ApiResponse:
        self._not_connected("list_events")

    def search_events(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        self._not_connected("search_events")

    def get_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        self._not_connected("get_event")

    def update_event(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        event_id: str,
        request: EventUpdate,
    ) -> ApiResponse:
        self._not_connected("update_event")

    def delete_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        self._not_connected("delete_event")

    def list_info(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        self._not_connected("list_info")

    def get_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        self._not_connected("get_info")

    def put_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str, value: str
    ) -> ApiResponse:
        self._not_connected("put_info")

    def delete_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        self._not_connected("delete_info")

    def create_document(
        self, caller: CallerContext, owner_id: str, target: Target, request: DocumentCreate
    ) -> ApiResponse:
        self._not_connected("create_document")

    def list_documents(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        self._not_connected("list_documents")

    def get_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        self._not_connected("get_document")

    def update_document(
        self,
        caller: CallerContext,
        owner_id: str,
        target: Target,
        document_id: str,
        request: DocumentUpdate,
    ) -> ApiResponse:
        self._not_connected("update_document")

    def delete_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        self._not_connected("delete_document")
