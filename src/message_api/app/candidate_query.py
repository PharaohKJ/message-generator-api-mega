"""これまでに提示した文章（Message_History）の一覧と Candidate の取得（要件 8）。

- GET /v1/candidates: Owner_ID と検索条件を検証し、JobRepository.search_candidates を呼ぶ。
- GET /v1/candidates/{candidate_id}: Candidate_ID で 1 件取得する。

AWS には依存せず、JobRepository を注入して使う。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from message_api.api.dispatcher import ApiResponse, CallerContext
from message_api.app.ports import CandidateRecord, InvalidCursorError, JobRepository
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem

OWNER_ID_MAX = 128  # OpenAPI の owner_id の maxLength
EVENT_REF_MAX = 100  # 要件 14.6
KEYWORD_MAX = 100  # 要件 8.3
LIMIT_MIN = 1  # 要件 8.6
LIMIT_MAX = 100
DEFAULT_LIMIT = 20

# 存在しない・他の API_Client・除外済み・Owner 単位の削除済みを区別しない（要件 8.11）。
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


def _check_limit(query: Mapping[str, str], errors: list[ErrorItem]) -> int:
    value = query.get("limit")
    if value is None:
        return DEFAULT_LIMIT
    reason = f"{LIMIT_MIN} 以上 {LIMIT_MAX} 以下の整数で指定してください。"
    text = value.strip()
    if not text.isascii() or not text.lstrip("-").isdigit():
        errors.append(ErrorItem("limit", reason))
        return DEFAULT_LIMIT
    number = int(text)
    if not LIMIT_MIN <= number <= LIMIT_MAX:
        errors.append(ErrorItem("limit", reason))
        return DEFAULT_LIMIT
    return number


def search_candidates(
    repo: JobRepository, caller: CallerContext, query: Mapping[str, str]
) -> ApiResponse:
    """GET /v1/candidates のユースケース（要件 8.1、8.7）。

    問題のある項目はすべて集め、項目名と理由を errors に載せて 400 invalid_request を返す
    （要件 8.2）。カーソルが不正な場合も 400 invalid_request（要件 8.9）。

    Returns:
        HTTP 200 と ``{"items": [...], "next_cursor": str | None}`` を持つ ApiResponse。

    Raises:
        ApiError: 検索条件またはカーソルが不正なとき（invalid_request、HTTP 400）。
    """
    errors: list[ErrorItem] = []

    owner_id = query.get("owner_id")
    if owner_id is None:
        errors.append(ErrorItem("owner_id", "必須の項目です。"))
    elif not 1 <= len(owner_id) <= OWNER_ID_MAX:
        errors.append(
            ErrorItem("owner_id", f"1 文字以上 {OWNER_ID_MAX} 文字以下で指定してください。")
        )

    platform = _check_text(query, "platform", OWNER_ID_MAX, errors)
    event_ref = _check_text(query, "event_ref", EVENT_REF_MAX, errors)
    keyword = _check_text(query, "keyword", KEYWORD_MAX, errors)
    created_from = _check_datetime(query, "created_from", errors)
    created_to = _check_datetime(query, "created_to", errors)
    if created_from is not None and created_to is not None and created_to < created_from:
        errors.append(ErrorItem("created_to", "終了日時は開始日時以降にしてください。"))
    limit = _check_limit(query, errors)
    cursor = query.get("cursor")
    if cursor is not None and not cursor:
        errors.append(ErrorItem("cursor", _INVALID_CURSOR_REASON))

    if errors:
        raise ApiError(build_error(ErrorCode.INVALID_REQUEST, _INVALID_MESSAGE, errors=errors))
    assert owner_id is not None  # errors が空なら owner_id は検証済み

    try:
        page = repo.search_candidates(
            caller.api_client_id,
            owner_id,
            platform=platform,
            event_ref=event_ref,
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

    return ApiResponse(
        status=200,
        body={
            "items": [_record_to_dict(record) for record in page.items],
            "next_cursor": page.next_cursor,
        },
    )


def _record_to_dict(record: CandidateRecord) -> dict[str, object]:
    """検索結果の 1 件を応答の辞書にする（要件 8.7）。値のない項目は None で示す。"""
    return {
        "candidate_id": record.candidate_id,
        "job_id": record.job_id,
        "body": record.body,
        "generation_mode": None if record.generation_mode is None else record.generation_mode.value,
        "platform": record.platform,
        "event_name": record.event_name,
        "event_ref": record.event_ref,
        "created_at": record.created_at.isoformat(),
    }


def get_candidate(repo: JobRepository, caller: CallerContext, candidate_id: str) -> ApiResponse:
    """GET /v1/candidates/{candidate_id} のユースケース（要件 8.4、8.11、8.12）。

    ``repo.get_candidate`` は、存在しない・他の API_Client に属する・論理削除済み
    （Content_Policy で除外したものと Owner 単位の削除を含む）のどの場合も None を返す。

    Returns:
        HTTP 200 と、Candidate の全項目に job_id・generation_mode・platform・event_name・
        event_ref・created_at を加えた辞書を持つ ApiResponse。

    Raises:
        ApiError: Candidate が見つからないとき（not_found、HTTP 404）。
    """
    stored = repo.get_candidate(candidate_id, caller.api_client_id)
    if stored is None:
        raise ApiError(build_error(ErrorCode.NOT_FOUND, _NOT_FOUND_MESSAGE))

    # Generation_Mode とイベント名は Candidate に保存せず、Job から補う（検索結果と同じ方式）。
    job = repo.get_job(stored.job_id, caller.api_client_id)
    event_name = None
    generation_mode = None
    if job is not None:
        generation_mode = job.generation_mode.value
        if job.input.event_info is not None:
            event_name = job.input.event_info.event_name

    body = stored.candidate.to_dict()
    body.update(
        {
            "job_id": stored.job_id,
            "generation_mode": generation_mode,
            "platform": stored.platform,
            "event_name": event_name,
            "event_ref": stored.event_ref,
            "created_at": stored.created_at.isoformat(),
        }
    )
    return ApiResponse(status=200, body=body)
