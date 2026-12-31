"""生成履歴（Candidate の一覧）と Candidate の取得（要件 8）。
- GET /v1/projects/{project_id}/candidates: 検索条件を検証し、search_candidates を呼ぶ。
- GET /v1/projects/{project_id}/candidates/{candidate_id}: Candidate_ID で 1 件取得する。
AWS には依存せず、JobRepository と ProjectRepository を注入して使う。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation_resources import validate_list_query
from message_api.app.job_query import require_project
from message_api.app.ports import (
    CandidateRecord,
    InvalidCursorError,
    JobRepository,
    ProjectRepository,
)
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem, Scope

ID_MAX = 128  # event_id、platform の最大の長さ
KEYWORD_MAX = 200  # q の最大の長さ

# 存在しない・別の API_Client・Owner・Project・除外済み・削除済みを区別しない（要件 8.11）。
_NOT_FOUND_MESSAGE = "指定された Candidate は見つかりません。"
_INVALID_MESSAGE = "検索条件に問題があります。"
_INVALID_CURSOR_REASON = "カーソルが正しくないか、この検索のものではありません。"


def _parse_aware_datetime(value: str) -> datetime | None:
    """タイムゾーン付きの ISO 8601 の日時を解釈する。解釈できない・時差がなければ None。"""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if "T" not in value.upper() or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _check_text(
    query: Mapping[str, str], name: str, max_length: int, errors: list[ErrorItem]
) -> str | None:
    """任意の文字列の条件を検査する。指定されていれば 1 文字以上 max_length 文字以下。"""
    value = query.get(name)
    if value is None:
        return None
    if not 1 <= len(value) <= max_length:
        errors.append(ErrorItem(name, f"1 文字以上 {max_length} 文字以下で指定してください。"))
        return None
    return value


def _check_datetime(
    query: Mapping[str, str], name: str, errors: list[ErrorItem]
) -> datetime | None:
    value = query.get(name)
    if value is None:
        return None
    parsed = _parse_aware_datetime(value)
    if parsed is None:
        errors.append(ErrorItem(name, "タイムゾーン付きの ISO 8601 形式の日時で指定してください。"))
    return parsed


def search_candidates(
    repo: JobRepository,
    projects: ProjectRepository,
    scope: Scope,
    project_id: str,
    query: Mapping[str, Sequence[str]],
) -> ApiResponse:
    """GET /v1/projects/{project_id}/candidates のユースケース（要件 8.1、8.7）。

    問題のある項目はすべて集め、項目名と理由を errors に載せて 400 invalid_request を返す
    （要件 8.2）。カーソルが不正な場合も 400 invalid_request（要件 8.9）。
    Project が存在しなければ 404。

    Returns:
        HTTP 200 と ``{"items": [...], "next_cursor": str}`` を持つ ApiResponse
        （``next_cursor`` は次のページがあるときだけ）。

    Raises:
        ApiError: 検索条件またはカーソルが不正なとき（invalid_request、HTTP 400）、
            Project が見つからないとき（not_found、HTTP 404）。
    """
    errors: list[ErrorItem] = []
    first = {name: values[0] for name, values in query.items() if values}
    event_id = _check_text(first, "event_id", ID_MAX, errors)
    platform = _check_text(first, "platform", ID_MAX, errors)
    keyword = _check_text(first, "q", KEYWORD_MAX, errors)
    created_from = _check_datetime(first, "created_from", errors)
    created_to = _check_datetime(first, "created_to", errors)
    if created_from is not None and created_to is not None and created_to < created_from:
        errors.append(ErrorItem("created_to", "終了日時は開始日時以降にしてください。"))
    limit = 50
    cursor: str | None = None
    try:
        paging = validate_list_query({k: v for k, v in query.items() if k in ("limit", "cursor")})
        limit, cursor = paging.limit, paging.cursor
    except ApiError as error:
        errors.extend(error.error.errors)
    if errors:
        raise ApiError(build_error(ErrorCode.INVALID_REQUEST, _INVALID_MESSAGE, errors=errors))
    require_project(projects, scope, project_id)
    try:
        page = repo.search_candidates(
            scope,
            project_id,
            event_id=event_id,
            platform=platform,
            created_from=created_from,
            created_to=created_to,
            keyword=keyword,
            limit=limit,
            cursor=cursor,
        )
    except InvalidCursorError as error:
        item = ErrorItem("cursor", _INVALID_CURSOR_REASON)
        raise ApiError(
            build_error(ErrorCode.INVALID_REQUEST, _INVALID_MESSAGE, errors=[item])
        ) from error
    body: dict[str, object] = {"items": [_record_to_dict(record) for record in page.items]}
    if page.next_cursor is not None:
        body["next_cursor"] = page.next_cursor
    return ApiResponse(status=200, body=body)


def _record_to_dict(record: CandidateRecord) -> dict[str, object]:
    """検索結果の 1 件を応答の辞書にする（要件 8.7）。値のない項目は None で示す。"""
    return {
        "candidate_id": record.candidate_id,
        "job_id": record.job_id,
        "project_id": record.project_id,
        "event_id": record.event_id,
        "body": record.body,
        "generation_mode": None if record.generation_mode is None else record.generation_mode.value,
        "platform": record.platform,
        "created_at": record.created_at.isoformat(),
    }


def get_candidate(
    repo: JobRepository,
    projects: ProjectRepository,
    scope: Scope,
    project_id: str,
    candidate_id: str,
) -> ApiResponse:
    """GET /v1/projects/{project_id}/candidates/{candidate_id} のユースケース（要件 8.4、8.11）。

    ``repo.get_candidate`` は、存在しない・別の API_Client・Owner・Project に属する・論理削除済み
    （Content_Policy で除外したものを含む）のどの場合も None を返す。

    Returns:
        HTTP 200 と、Candidate の全項目に job_id・project_id・event_id・generation_mode・
        platform・created_at を加えた辞書を持つ ApiResponse。

    Raises:
        ApiError: Project または Candidate が見つからないとき（not_found、HTTP 404）。
    """
    require_project(projects, scope, project_id)
    stored = repo.get_candidate(scope, project_id, candidate_id)
    if stored is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))
    body = stored.candidate.to_dict()
    body.update(
        {
            "job_id": stored.job_id,
            "project_id": stored.project_id,
            "event_id": stored.event_id,
            "generation_mode": (
                None if stored.generation_mode is None else stored.generation_mode.value
            ),
            "platform": stored.platform,
            "created_at": stored.created_at.isoformat(),
        }
    )
    return ApiResponse(status=200, body=body)
