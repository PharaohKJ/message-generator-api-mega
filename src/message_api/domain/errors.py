"""エラーコード・HTTP ステータス・retryable の対応表と、エラー応答・Result_Envelope の組み立て。

同期レスポンスのエラーと、failed の Result_Envelope のエラーが同じエラーコードと
retryable を持つように、どちらも ``ErrorBody`` を 1 回だけ組み立てて共有する（要件 14.9、16.6）。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from types import MappingProxyType
from typing import Any

from message_api.domain.enums import ErrorCode, JobStatus
from message_api.domain.models import (
    Candidate,
    ErrorBody,
    ErrorItem,
    GenerationJob,
    ResultEnvelope,
    Warning,
)

# エラーコードごとの HTTP ステータス（design「HTTP ステータスとエラーコードの対応」）。
# content_policy_violation と content_check_unavailable は予約で、初版では発生しない。
# candidate_not_in_parent_job は 400。
HTTP_STATUS_BY_ERROR_CODE = MappingProxyType(
    {
        ErrorCode.UNAUTHORIZED: 401,
        ErrorCode.FORBIDDEN: 403,
        ErrorCode.INVALID_REQUEST: 400,
        ErrorCode.UNSUPPORTED_VALUE: 400,
        ErrorCode.UNKNOWN_STYLE_PRESET: 400,
        ErrorCode.REFERENCE_NOT_FOUND: 400,
        ErrorCode.CANDIDATE_NOT_IN_PARENT_JOB: 400,
        ErrorCode.REQUEST_TOO_LARGE: 413,
        ErrorCode.NOT_FOUND: 404,
        ErrorCode.PARENT_JOB_NOT_SUCCEEDED: 409,
        ErrorCode.IDEMPOTENCY_KEY_CONFLICT: 409,
        ErrorCode.LENGTH_LIMIT_UNMET: 422,
        ErrorCode.NO_NEW_CANDIDATE: 422,
        ErrorCode.CONTENT_POLICY_VIOLATION: 422,
        ErrorCode.CONTENT_CHECK_UNAVAILABLE: 503,
        ErrorCode.MODEL_UNAVAILABLE: 503,
        ErrorCode.RATE_LIMIT_EXCEEDED: 429,
        ErrorCode.DAILY_QUOTA_EXCEEDED: 429,
        ErrorCode.TIMEOUT: 504,
        # 予期しない障害。詳細は応答に出さず、ログにだけ出す。retryable=false（要件 14.8）。
        ErrorCode.INTERNAL_ERROR: 500,
        # ヘルスチェックの 503 と、API Gateway の 5xx のうち一時的な不可。retryable=true。
        ErrorCode.SERVICE_UNAVAILABLE: 503,
        # Info・Document の件数が上限に達している。再送しても変わらないので retryable=false。
        ErrorCode.RESOURCE_LIMIT_EXCEEDED: 422,
        # version の競合が 3 回続いた。読み込みからやり直せば成功しうるので retryable=true
        # （要件 16.2、16.6）。
        ErrorCode.CONCURRENT_UPDATE: 409,
    }
)

# 親の Generation_Job がまだ終わっていないために再送で成功しうる状態（要件 10.7、14.8）。
_PARENT_IN_PROGRESS = frozenset({JobStatus.QUEUED, JobStatus.PROCESSING})


def http_status_for(code: ErrorCode) -> int:
    """エラーコードに対応する HTTP ステータスを返す。"""
    return HTTP_STATUS_BY_ERROR_CODE[code]


def is_retryable(code: ErrorCode, *, parent_state: JobStatus | None = None) -> bool:
    """エラーが retryable かを返す（要件 14.8）。

    true になるのは、HTTP ステータスが 429（daily_quota_exceeded を除く）・503・504 のとき、
    concurrent_update（409）のとき、および元の Generation_Job が queued または processing のときの
    parent_job_not_succeeded だけ。それ以外は false。
    """
    if code is ErrorCode.PARENT_JOB_NOT_SUCCEEDED:
        return parent_state in _PARENT_IN_PROGRESS
    if code is ErrorCode.DAILY_QUOTA_EXCEEDED:
        return False
    if code is ErrorCode.CONCURRENT_UPDATE:
        return True
    return http_status_for(code) in (429, 503, 504)


def build_error(
    code: ErrorCode,
    message: str,
    *,
    job_id: str | None = None,
    errors: Iterable[ErrorItem] = (),
    parent_state: JobStatus | None = None,
) -> ErrorBody:
    """共通のエラー形式を組み立てる（要件 14.1）。

    retryable は ``is_retryable`` で決める。
    parent_state は parent_job_not_succeeded のときだけ使う。
    Retry-After と quota_reset_at は HTTP の応答に載せる値なので ``ApiError`` が持つ。
    """
    return ErrorBody(
        error_code=code,
        message=message,
        retryable=is_retryable(code, parent_state=parent_state),
        job_id=job_id,
        errors=tuple(errors),
    )


def error_body_to_dict(body: ErrorBody, quota_reset_at: datetime | None = None) -> dict[str, Any]:
    """ErrorBody を OpenAPI の ErrorResponse の辞書にする（要件 14.1）。

    error_code、message、retryable、job_id（発行前は None）、errors（なければ空の配列）を
    常に含める。応答の形をすべてのエラーでそろえるため。
    quota_reset_at は値があるときだけ含める。
    """
    result: dict[str, Any] = {
        "error_code": body.error_code.value,
        "message": body.message,
        "retryable": body.retryable,
        "job_id": body.job_id,
        "errors": [_error_item_to_dict(item) for item in body.errors],
    }
    if quota_reset_at is not None:
        result["quota_reset_at"] = quota_reset_at.isoformat()
    return result


def _error_item_to_dict(item: ErrorItem) -> dict[str, Any]:
    """ErrorItem を OpenAPI の ErrorItem の辞書にする。"""
    result: dict[str, Any] = {"field": item.field, "reason": item.reason}
    if item.error_code is not None:
        result["error_code"] = item.error_code.value
    if item.supported_values is not None:
        result["supported_values"] = list(item.supported_values)
    return result


class ApiError(Exception):
    """共通のエラー形式で返すための例外。ハンドラが捕まえて応答に変換する。

    ``retry_after``（秒、1 以上）は rate_limit_exceeded の Retry-After ヘッダ用（要件 22.3）、
    ``quota_reset_at`` は daily_quota_exceeded の上限リセット日時用（要件 22.4）。
    """

    def __init__(
        self,
        error: ErrorBody,
        *,
        retry_after: int | None = None,
        quota_reset_at: datetime | None = None,
    ) -> None:
        super().__init__(error.message)
        if retry_after is not None and retry_after < 1:
            raise ValueError("retry_after は 1 以上の整数にする")
        self.error = error
        self.retry_after = retry_after
        self.quota_reset_at = quota_reset_at

    @property
    def http_status(self) -> int:
        """このエラーの HTTP ステータス。"""
        return http_status_for(self.error.error_code)


def build_failed_envelope(job: GenerationJob, error: ErrorBody) -> ResultEnvelope:
    """failed の Generation_Job の Result_Envelope を組み立てる（要件 14.9、16.6）。

    Candidate は空、error は同期レスポンスと同じ ErrorBody をそのまま持つ。
    """
    return _envelope(job, JobStatus.FAILED, candidates=(), warnings=(), error=error)


def build_envelope(
    job: GenerationJob,
    candidates: Iterable[Candidate] = (),
    warnings: Iterable[Warning] = (),
) -> ResultEnvelope:
    """取得した時点の状態に応じた Result_Envelope を組み立てる（要件 2.10〜2.12、17.3、17.10）。

    - queued / processing: Candidate・警告は空、error は None。
    - succeeded: 渡された Candidate と警告を持つ。error は None。
    - failed: Candidate は空で、job.error を持つ（なければ組み立てられないので ValueError）。
    """
    if job.status is JobStatus.FAILED:
        if job.error is None:
            raise ValueError("failed の Generation_Job には error が必要")
        return build_failed_envelope(job, job.error)
    if job.status is JobStatus.SUCCEEDED:
        return _envelope(
            job, job.status, candidates=tuple(candidates), warnings=tuple(warnings), error=None
        )
    return _envelope(job, job.status, candidates=(), warnings=(), error=None)


def _envelope(
    job: GenerationJob,
    status: JobStatus,
    *,
    candidates: tuple[Candidate, ...],
    warnings: tuple[Warning, ...],
    error: ErrorBody | None,
) -> ResultEnvelope:
    """Generation_Job の共通項目を写して ResultEnvelope を作る。"""
    return ResultEnvelope(
        job_id=job.job_id,
        status=status,
        project_id=job.project_id,
        event_id=job.input.event_id,
        generation_mode=job.generation_mode,
        platform=job.platform,
        instruction=job.input.instruction,
        style_parameters=job.style_parameters,
        created_at=job.created_at,
        updated_at=job.updated_at,
        parent_job_id=job.parent_job_id,
        proofread_level=job.proofread_level,
        reference_messages=job.reference_messages,
        candidates=candidates,
        warnings=warnings,
        context=job.context if status is JobStatus.SUCCEEDED else None,
        error=error,
        correlation_id=job.correlation_id,
    )
