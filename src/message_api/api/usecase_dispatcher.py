"""ユースケース層に接続した Dispatcher（``Dispatcher`` Protocol の実装）。

API 層（``routes/*.py``）が呼ぶ操作を、ユースケース層の関数に対応付ける。

- 起動時の読み込みに失敗しているときは、ヘルスチェックを除くすべての操作を 503 で止める
  （``bootstrap.guard_request``。要件 24.6）。
- SSM の設定データを読めないとき（``CatalogConfigError``）は 503（service_unavailable）にする。
  詳細は応答に出さず、ログにだけ残す。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from typing import TypeVar

from message_api.api.bootstrap import Bootstrap, guard_request
from message_api.api.dispatcher import ApiResponse, CallerContext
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
from message_api.app import (
    candidate_query,
    catalog,
    documents,
    events,
    info,
    job_query,
    owner_deletion,
    projects,
    tag_search,
)
from message_api.app.catalog import CatalogConfigError, CatalogSource
from message_api.app.health import HealthProbe, check_health
from message_api.app.job_creation import GenerationJobService
from message_api.app.ports import JobRepository, ProjectRepository
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import Scope, Target

logger = logging.getLogger(__name__)

T = TypeVar("T")


class UseCaseDispatcher:
    """ユースケース層に接続した Dispatcher。"""

    def __init__(
        self,
        *,
        repo: JobRepository,
        project_repo: ProjectRepository,
        catalog_source: CatalogSource,
        job_service: GenerationJobService,
        health_probe: HealthProbe,
        boot: Bootstrap,
    ) -> None:
        self._repo = repo
        self._projects = project_repo
        self._catalog = catalog_source
        self._jobs = job_service
        self._probe = health_probe
        self._boot = boot

    # ---- 共通 ----

    def _guard(self, operation: str) -> None:
        """起動時の読み込みに失敗していれば、処理せずに 503 の ApiError を送出する。"""
        error = guard_request(self._boot, operation)
        if error is not None:
            raise error

    def _with_catalog(self, call: Callable[[], T]) -> T:
        """設定データを読めないときは、詳細を出さずに 503 にする。"""
        try:
            return call()
        except CatalogConfigError:
            logger.exception("Platform または Style_Preset の設定データを読めなかった")
            raise ApiError(
                build_error(ErrorCode.SERVICE_UNAVAILABLE, "サービスを利用できません")
            ) from None

    def _scope(self, caller: CallerContext, owner_id: str) -> Scope:
        return Scope(caller.api_client_id, owner_id)

    # ---- Dispatcher ----

    def validation_context(self, caller: CallerContext) -> ValidationContext:
        self._guard("validation_context")
        return self._with_catalog(lambda: catalog.build_validation_context(self._catalog))

    def health(self) -> ApiResponse:
        return check_health(self._probe, startup_errors=self._boot.startup_errors)

    def list_platforms(self, caller: CallerContext) -> ApiResponse:
        self._guard("list_platforms")
        return self._with_catalog(lambda: catalog.list_platforms(self._catalog))

    def list_style_presets(self, caller: CallerContext) -> ApiResponse:
        self._guard("list_style_presets")
        return self._with_catalog(lambda: catalog.list_style_presets(self._catalog))

    def create_generation_job(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        idempotency_key: str | None,
        request: GenerationRequest,
    ) -> ApiResponse:
        self._guard("create_generation_job")
        return self._with_catalog(
            lambda: self._jobs.create(caller, owner_id, project_id, idempotency_key, request)
        )

    def get_generation_job(
        self, caller: CallerContext, owner_id: str, project_id: str, job_id: str
    ) -> ApiResponse:
        self._guard("get_generation_job")
        return job_query.get_generation_job(
            self._repo, self._projects, self._scope(caller, owner_id), project_id, job_id
        )

    def create_regeneration(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        job_id: str,
        idempotency_key: str | None,
        request: RegenerationRequest,
    ) -> ApiResponse:
        self._guard("create_regeneration")
        return self._with_catalog(
            lambda: self._jobs.regenerate(
                caller, owner_id, project_id, job_id, idempotency_key, request
            )
        )

    def search_candidates(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        query: Mapping[str, Sequence[str]],
    ) -> ApiResponse:
        self._guard("search_candidates")
        return candidate_query.search_candidates(
            self._repo, self._projects, self._scope(caller, owner_id), project_id, query
        )

    def get_candidate(
        self, caller: CallerContext, owner_id: str, project_id: str, candidate_id: str
    ) -> ApiResponse:
        self._guard("get_candidate")
        return candidate_query.get_candidate(
            self._repo, self._projects, self._scope(caller, owner_id), project_id, candidate_id
        )

    def delete_owner(
        self,
        caller: CallerContext,
        owner_id: str,
        *,
        remaining_time_ms: Callable[[], int] | None = None,
    ) -> ApiResponse:
        self._guard("delete_owner")
        return owner_deletion.delete_owner_data(
            self._projects, self._scope(caller, owner_id), remaining_time_ms=remaining_time_ms
        )

    # ---- リソース（Project・Event・Info・Document・Tag 検索）----

    def create_project(
        self, caller: CallerContext, owner_id: str, request: ProjectCreate
    ) -> ApiResponse:
        self._guard("create_project")
        return projects.create_project(self._projects, self._scope(caller, owner_id), request)

    def list_projects(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        self._guard("list_projects")
        return projects.list_projects(self._projects, self._scope(caller, owner_id), query)

    def get_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        self._guard("get_project")
        return projects.get_project(self._projects, self._scope(caller, owner_id), project_id)

    def update_project(
        self, caller: CallerContext, owner_id: str, project_id: str, request: ProjectUpdate
    ) -> ApiResponse:
        self._guard("update_project")
        return projects.update_project(
            self._projects, self._scope(caller, owner_id), project_id, request
        )

    def delete_project(self, caller: CallerContext, owner_id: str, project_id: str) -> ApiResponse:
        self._guard("delete_project")
        return projects.delete_project(self._projects, self._scope(caller, owner_id), project_id)

    def create_event(
        self, caller: CallerContext, owner_id: str, project_id: str, request: EventCreate
    ) -> ApiResponse:
        self._guard("create_event")
        return events.create_event(
            self._projects, self._scope(caller, owner_id), project_id, request
        )

    def list_events(
        self, caller: CallerContext, owner_id: str, project_id: str, query: ListQuery
    ) -> ApiResponse:
        self._guard("list_events")
        return events.list_events(self._projects, self._scope(caller, owner_id), project_id, query)

    def search_events(self, caller: CallerContext, owner_id: str, query: ListQuery) -> ApiResponse:
        self._guard("search_events")
        return tag_search.search_events(self._projects, self._scope(caller, owner_id), query)

    def get_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        self._guard("get_event")
        return events.get_event(self._projects, self._scope(caller, owner_id), project_id, event_id)

    def update_event(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        event_id: str,
        request: EventUpdate,
    ) -> ApiResponse:
        self._guard("update_event")
        return events.update_event(
            self._projects, self._scope(caller, owner_id), project_id, event_id, request
        )

    def delete_event(
        self, caller: CallerContext, owner_id: str, project_id: str, event_id: str
    ) -> ApiResponse:
        self._guard("delete_event")
        return events.delete_event(
            self._projects, self._scope(caller, owner_id), project_id, event_id
        )

    def list_info(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        self._guard("list_info")
        return info.list_info(self._projects, self._scope(caller, owner_id), target)

    def get_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        self._guard("get_info")
        return info.get_info(self._projects, self._scope(caller, owner_id), target, key)

    def put_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str, value: str
    ) -> ApiResponse:
        self._guard("put_info")
        return info.put_info(self._projects, self._scope(caller, owner_id), target, key, value)

    def delete_info(
        self, caller: CallerContext, owner_id: str, target: Target, key: str
    ) -> ApiResponse:
        self._guard("delete_info")
        return info.delete_info(self._projects, self._scope(caller, owner_id), target, key)

    def create_document(
        self, caller: CallerContext, owner_id: str, target: Target, request: DocumentCreate
    ) -> ApiResponse:
        self._guard("create_document")
        return documents.create_document(
            self._projects, self._scope(caller, owner_id), target, request
        )

    def list_documents(self, caller: CallerContext, owner_id: str, target: Target) -> ApiResponse:
        self._guard("list_documents")
        return documents.list_documents(self._projects, self._scope(caller, owner_id), target)

    def get_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        self._guard("get_document")
        return documents.get_document(
            self._projects, self._scope(caller, owner_id), target, document_id
        )

    def update_document(
        self,
        caller: CallerContext,
        owner_id: str,
        target: Target,
        document_id: str,
        request: DocumentUpdate,
    ) -> ApiResponse:
        self._guard("update_document")
        return documents.update_document(
            self._projects, self._scope(caller, owner_id), target, document_id, request
        )

    def delete_document(
        self, caller: CallerContext, owner_id: str, target: Target, document_id: str
    ) -> ApiResponse:
        self._guard("delete_document")
        return documents.delete_document(
            self._projects, self._scope(caller, owner_id), target, document_id
        )
