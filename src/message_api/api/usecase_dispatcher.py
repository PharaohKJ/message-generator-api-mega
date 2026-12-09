"""ユースケース層に接続した Dispatcher（``Dispatcher`` Protocol の実装）。

API 層（``app.py``）が呼ぶ 9 操作を、ユースケース層の関数に対応付ける。

- 起動時の読み込みに失敗しているときは、ヘルスチェックを除くすべての操作を 503 で止める
  （``bootstrap.guard_request``。要件 24.6）。
- SSM の設定データを読めないとき（``CatalogConfigError``）は 503（service_unavailable）にする。
  詳細は応答に出さず、ログにだけ残す。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TypeVar

from message_api.api.bootstrap import Bootstrap, guard_request
from message_api.api.dispatcher import ApiResponse, CallerContext
from message_api.api.validation import GenerationRequest, RegenerationRequest, ValidationContext
from message_api.app import candidate_query, catalog, job_query, owner_deletion
from message_api.app.catalog import CatalogConfigError, CatalogSource
from message_api.app.health import HealthProbe, check_health
from message_api.app.job_creation import GenerationJobService
from message_api.app.ports import JobRepository
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error

logger = logging.getLogger(__name__)

T = TypeVar("T")


class UseCaseDispatcher:
    """ユースケース層に接続した Dispatcher。"""

    def __init__(
        self,
        *,
        repo: JobRepository,
        catalog_source: CatalogSource,
        job_service: GenerationJobService,
        health_probe: HealthProbe,
        boot: Bootstrap,
    ) -> None:
        self._repo = repo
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
        self, caller: CallerContext, request: GenerationRequest
    ) -> ApiResponse:
        self._guard("create_generation_job")
        return self._with_catalog(lambda: self._jobs.create(caller, request))

    def get_generation_job(self, caller: CallerContext, job_id: str) -> ApiResponse:
        self._guard("get_generation_job")
        return job_query.get_generation_job(self._repo, caller, job_id)

    def create_regeneration(
        self, caller: CallerContext, job_id: str, request: RegenerationRequest
    ) -> ApiResponse:
        self._guard("create_regeneration")
        return self._with_catalog(lambda: self._jobs.regenerate(caller, job_id, request))

    def search_candidates(self, caller: CallerContext, query: Mapping[str, str]) -> ApiResponse:
        self._guard("search_candidates")
        return candidate_query.search_candidates(self._repo, caller, query)

    def get_candidate(self, caller: CallerContext, candidate_id: str) -> ApiResponse:
        self._guard("get_candidate")
        return candidate_query.get_candidate(self._repo, caller, candidate_id)

    def delete_owner(self, caller: CallerContext, owner_id: str) -> ApiResponse:
        self._guard("delete_owner")
        return owner_deletion.delete_owner_data(self._repo, caller, owner_id)
