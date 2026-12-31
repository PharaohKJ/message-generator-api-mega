"""エラーの対応表と、エラー応答・Result_Envelope の組み立ての単体テスト。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    WarningKind,
)
from message_api.domain.errors import (
    ApiError,
    build_envelope,
    build_error,
    build_failed_envelope,
    http_status_for,
    is_retryable,
)
from message_api.domain.models import (
    Candidate,
    ErrorItem,
    GenerationJob,
    JobInput,
    StyleParameters,
    Warning,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)


def _job(status: JobStatus, error=None) -> GenerationJob:
    return GenerationJob(
        job_id="j1",
        api_client_id="client",
        owner_id="owner",
        status=status,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(),
        style_parameters=StyleParameters("friendly", "da", "short", "few", 1, "ja"),
        created_at=T0,
        updated_at=T0,
        correlation_id="corr",
        error=error,
    )


CANDIDATE = Candidate(candidate_id="c1", body="本文", hashtags=("#a",), length=2)
WARNING = Warning(kind=WarningKind.LENGTH_EXCEEDED, message="超過")


@pytest.mark.parametrize("code", list(ErrorCode))
def test_全エラーコードに_http_ステータスが決まっている(code: ErrorCode) -> None:
    assert 400 <= http_status_for(code) <= 599


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ErrorCode.UNAUTHORIZED, 401),
        (ErrorCode.FORBIDDEN, 403),
        (ErrorCode.INVALID_REQUEST, 400),
        (ErrorCode.REQUEST_TOO_LARGE, 413),
        (ErrorCode.NOT_FOUND, 404),
        (ErrorCode.PARENT_JOB_NOT_SUCCEEDED, 409),
        (ErrorCode.IDEMPOTENCY_KEY_CONFLICT, 409),
        (ErrorCode.LENGTH_LIMIT_UNMET, 422),
        (ErrorCode.NO_NEW_CANDIDATE, 422),
        (ErrorCode.CONTENT_POLICY_VIOLATION, 422),
        (ErrorCode.MODEL_UNAVAILABLE, 503),
        (ErrorCode.CONTENT_CHECK_UNAVAILABLE, 503),
        (ErrorCode.RATE_LIMIT_EXCEEDED, 429),
        (ErrorCode.DAILY_QUOTA_EXCEEDED, 429),
        (ErrorCode.TIMEOUT, 504),
        (ErrorCode.INTERNAL_ERROR, 500),
        (ErrorCode.SERVICE_UNAVAILABLE, 503),
        (ErrorCode.RESOURCE_LIMIT_EXCEEDED, 422),
        (ErrorCode.CONCURRENT_UPDATE, 409),
    ],
)
def test_design_の対応表どおりのステータス(code: ErrorCode, status: int) -> None:
    assert http_status_for(code) == status


@pytest.mark.parametrize("code", list(ErrorCode))
def test_retryable_は規則どおり(code: ErrorCode) -> None:
    expected = code in {
        ErrorCode.RATE_LIMIT_EXCEEDED,
        ErrorCode.MODEL_UNAVAILABLE,
        ErrorCode.CONTENT_CHECK_UNAVAILABLE,
        ErrorCode.TIMEOUT,
        ErrorCode.SERVICE_UNAVAILABLE,
        ErrorCode.CONCURRENT_UPDATE,
    }
    assert is_retryable(code) is expected


def test_daily_quota_exceeded_は_429_でも_retryable_ではない() -> None:
    assert http_status_for(ErrorCode.DAILY_QUOTA_EXCEEDED) == 429
    assert is_retryable(ErrorCode.DAILY_QUOTA_EXCEEDED) is False


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (JobStatus.QUEUED, True),
        (JobStatus.PROCESSING, True),
        (JobStatus.FAILED, False),
        (JobStatus.SUCCEEDED, False),
        (None, False),
    ],
)
def test_parent_job_not_succeeded_の_retryable_は元の状態で変わる(
    state: JobStatus | None, expected: bool
) -> None:
    assert is_retryable(ErrorCode.PARENT_JOB_NOT_SUCCEEDED, parent_state=state) is expected


def test_parent_state_は他のコードの_retryable_に影響しない() -> None:
    assert is_retryable(ErrorCode.NOT_FOUND, parent_state=JobStatus.QUEUED) is False


def test_build_error_は共通形式を組み立てる() -> None:
    item = ErrorItem(field="bullet_points", reason="必須")
    body = build_error(ErrorCode.INVALID_REQUEST, "入力が不正", job_id="j1", errors=[item])
    assert body.to_dict() == {
        "error_code": "invalid_request",
        "message": "入力が不正",
        "retryable": False,
        "job_id": "j1",
        "errors": [item.to_dict()],
    }


def test_build_error_の既定は_job_id_なしで_errors_は空() -> None:
    body = build_error(ErrorCode.TIMEOUT, "時間切れ")
    assert body.job_id is None
    assert body.errors == ()
    assert body.retryable is True


def test_build_error_は親の状態で_retryable_を決める() -> None:
    running = build_error(
        ErrorCode.PARENT_JOB_NOT_SUCCEEDED, "処理中", parent_state=JobStatus.PROCESSING
    )
    failed = build_error(ErrorCode.PARENT_JOB_NOT_SUCCEEDED, "失敗", parent_state=JobStatus.FAILED)
    assert running.retryable is True
    assert failed.retryable is False


@pytest.mark.parametrize("code", list(ErrorCode))
def test_failed_の_envelope_は_errorbody_と_コードと_retryable_が一致する(
    code: ErrorCode,
) -> None:
    error = build_error(code, "失敗", job_id="j1", parent_state=JobStatus.QUEUED)
    envelope = build_failed_envelope(_job(JobStatus.PROCESSING), error)
    assert envelope.status is JobStatus.FAILED
    assert envelope.candidates == ()
    assert envelope.error is not None
    assert envelope.error.error_code == error.error_code
    assert envelope.error.retryable == error.retryable


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.PROCESSING])
def test_未完了の_envelope_は_candidate_が空で_error_なし(status: JobStatus) -> None:
    envelope = build_envelope(_job(status), [CANDIDATE], [WARNING])
    assert envelope.status is status
    assert envelope.candidates == ()
    assert envelope.warnings == ()
    assert envelope.error is None


def test_succeeded_の_envelope_は_candidate_と警告を持つ() -> None:
    envelope = build_envelope(_job(JobStatus.SUCCEEDED), [CANDIDATE], [WARNING])
    assert envelope.status is JobStatus.SUCCEEDED
    assert envelope.candidates == (CANDIDATE,)
    assert envelope.warnings == (WARNING,)
    assert envelope.error is None
    assert envelope.job_id == "j1"
    assert envelope.correlation_id == "corr"


def test_failed_の_envelope_は_job_の_error_を持ち_candidate_は空() -> None:
    error = build_error(ErrorCode.MODEL_UNAVAILABLE, "使えない", job_id="j1")
    envelope = build_envelope(_job(JobStatus.FAILED, error), [CANDIDATE], [WARNING])
    assert envelope.candidates == ()
    assert envelope.warnings == ()
    assert envelope.error == error


def test_failed_で_error_がない_job_は_envelope_にできない() -> None:
    with pytest.raises(ValueError):
        build_envelope(_job(JobStatus.FAILED))


def test_api_error_は_errorbody_と_http_ステータスを持つ() -> None:
    error = build_error(ErrorCode.RATE_LIMIT_EXCEEDED, "多すぎる")
    exc = ApiError(error, retry_after=3)
    assert exc.error is error
    assert exc.http_status == 429
    assert exc.retry_after == 3
    assert str(exc) == "多すぎる"


def test_api_error_は_retry_after_が_1_未満なら拒否する() -> None:
    error = build_error(ErrorCode.RATE_LIMIT_EXCEEDED, "多すぎる")
    with pytest.raises(ValueError):
        ApiError(error, retry_after=0)


def test_envelope_は_job_を書き換えない() -> None:
    job = _job(JobStatus.PROCESSING)
    before = replace(job)
    build_failed_envelope(job, build_error(ErrorCode.TIMEOUT, "x"))
    assert job == before
