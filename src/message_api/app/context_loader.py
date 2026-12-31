"""生成に使う Context（Project と Event の Info・Document）の読み込みと組み立て（design の手順 7）。

保存済みの Info と Document を Project と Event ごとに読み、``assemble_context`` で
Context_Budget に収まるよう優先順位の高い順に入れる。生成のたびに最新の内容から組み立てる
（再生成でも、親の時点の内容は使わない）。
"""

from __future__ import annotations

from message_api.app.ports import ProjectRepository, StorageUnavailableError
from message_api.domain.context import AssembledContext, assemble_context
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ContextSources, Scope

_NOT_FOUND_MESSAGE = "指定された Project または Event は見つかりません。"


def load_context(
    repo: ProjectRepository,
    scope: Scope,
    project_id: str,
    event_id: str | None,
    *,
    output_language: str,
) -> tuple[ContextSources, AssembledContext]:
    """Context の材料を読んで組み立てる。曜日の表記は ``output_language`` に合わせる。

    Raises:
        ApiError: Project または Event が存在しない・削除済み（not_found）、保存先を読めない
            （service_unavailable、retryable=true）。
    """
    try:
        sources = repo.load_context_sources(scope, project_id, event_id)
    except StorageUnavailableError as error:
        raise ApiError(
            build_error(ErrorCode.SERVICE_UNAVAILABLE, "サービスを一時的に利用できません")
        ) from error
    if sources is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))
    context = assemble_context(
        sources.project,
        sources.event,
        sources.project_info,
        sources.event_info,
        sources.project_documents,
        sources.event_documents,
        output_language=output_language,
    )
    return sources, context
