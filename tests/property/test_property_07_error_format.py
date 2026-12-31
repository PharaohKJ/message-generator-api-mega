"""Property 7: エラー応答の共通形式と retryable の対応は一貫する。

**Validates: Requirements 14.1, 14.8, 10.7**

任意のエラーコードについて、エラー応答は error_code・message・retryable を持ち、
error_code は OpenAPI の列挙のいずれかで、HTTP ステータスは 4xx または 5xx になる。
retryable は、429（daily_quota_exceeded を除く）・503・504・concurrent_update（409）と、
queued／processing の親に対する parent_job_not_succeeded のときだけ true になる。
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime
from pathlib import Path

import yaml
from hypothesis import given
from hypothesis import strategies as st

from message_api.api.app import error_response_body, error_to_response
from message_api.domain.enums import ErrorCode, GenerationMode, JobStatus, MessageType
from message_api.domain.errors import (
    HTTP_STATUS_BY_ERROR_CODE,
    ApiError,
    build_error,
    build_failed_envelope,
    http_status_for,
    is_retryable,
)
from message_api.domain.models import ErrorItem, GenerationJob, JobInput, StyleParameters

_OPENAPI_PATH = Path(__file__).resolve().parents[2] / "openapi" / "message-api-v1.yaml"
_OPENAPI = yaml.safe_load(_OPENAPI_PATH.read_text(encoding="utf-8"))
OPENAPI_ERROR_CODES = frozenset(_OPENAPI["components"]["schemas"]["ErrorCode"]["enum"])

_T0 = datetime(2025, 1, 1, tzinfo=UTC)

error_codes = st.sampled_from(list(ErrorCode))
messages = st.text(max_size=200)
job_ids = st.one_of(st.none(), st.text(min_size=1, max_size=40))
parent_states = st.one_of(st.none(), st.sampled_from(list(JobStatus)))
error_items = st.builds(
    ErrorItem,
    field=st.text(min_size=1, max_size=30),
    reason=st.text(max_size=100),
    error_code=st.one_of(st.none(), error_codes),
    supported_values=st.one_of(st.none(), st.lists(st.text(max_size=10), max_size=5).map(tuple)),
)
error_lists = st.lists(error_items, max_size=4)


def _expected_retryable(code: ErrorCode, parent_state: JobStatus | None) -> bool:
    """要件 14.8、10.7 の文言から直接導いた期待値（実装とは独立に書く）。"""
    if code is ErrorCode.PARENT_JOB_NOT_SUCCEEDED:
        return parent_state in (JobStatus.QUEUED, JobStatus.PROCESSING)
    if code is ErrorCode.CONCURRENT_UPDATE:
        return True  # 要件 16.2、16.6
    status = HTTP_STATUS_BY_ERROR_CODE[code]
    if status == 429:
        return code is not ErrorCode.DAILY_QUOTA_EXCEEDED
    return status in (503, 504)


def _failed_job(error) -> GenerationJob:
    """failed の Generation_Job を作る。"""
    return GenerationJob(
        job_id="job-1",
        api_client_id="client",
        owner_id="owner",
        status=JobStatus.FAILED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(),
        style_parameters=StyleParameters("friendly", "polite", "short", "few", 1, "ja"),
        created_at=_T0,
        updated_at=_T0,
        error=error,
    )


@given(
    code=error_codes,
    message=messages,
    job_id=job_ids,
    errors=error_lists,
    parent_state=parent_states,
)
def test_エラー応答は共通形式で返りエラーコードは_openapi_の列挙に含まれる(
    code, message, job_id, errors, parent_state
) -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.1**
    """
    body = build_error(code, message, job_id=job_id, errors=errors, parent_state=parent_state)
    assert body.error_code is code
    assert body.message == message
    assert isinstance(body.retryable, bool)

    error = ApiError(body)
    response_body = error_response_body(error)
    assert {"error_code", "message", "retryable"} <= response_body.keys()
    assert response_body["error_code"] == code.value
    assert response_body["error_code"] in OPENAPI_ERROR_CODES
    assert response_body["message"] == message
    assert response_body["retryable"] is body.retryable

    response = error_to_response(error)
    assert 400 <= response.status_code <= 599
    assert response.status_code == http_status_for(code)


@given(code=error_codes, parent_state=parent_states)
def test_retryable_は規定の条件のときだけ_true_になる(code, parent_state) -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.8, 10.7**
    """
    assert is_retryable(code, parent_state=parent_state) is _expected_retryable(code, parent_state)


def test_全てのエラーコードと親の状態の組で_retryable_の対応が成り立つ() -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.8, 10.7**
    """
    for code, parent_state in itertools.product(ErrorCode, [None, *JobStatus]):
        assert is_retryable(code, parent_state=parent_state) is _expected_retryable(
            code, parent_state
        ), (code, parent_state)


@given(code=error_codes, message=messages, parent_state=parent_states)
def test_build_error_の_retryable_は_is_retryable_と一致する(code, message, parent_state) -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.8, 10.7**
    """
    body = build_error(code, message, parent_state=parent_state)
    assert body.retryable is is_retryable(code, parent_state=parent_state)


@given(
    code=error_codes,
    message=messages,
    job_id=job_ids,
    errors=error_lists,
    parent_state=parent_states,
)
def test_failed_の_result_envelope_は同期応答と同じエラーコードと_retryable_を持つ(
    code, message, job_id, errors, parent_state
) -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.1, 14.8**（要件 14.9 の一致も確かめる）
    """
    body = build_error(code, message, job_id=job_id, errors=errors, parent_state=parent_state)
    envelope = build_failed_envelope(_failed_job(body), body)
    sync_body = error_response_body(ApiError(body))

    assert envelope.error is not None
    assert envelope.error.error_code.value == sync_body["error_code"]
    assert envelope.error.retryable is sync_body["retryable"]
    assert envelope.error.message == sync_body["message"]
    assert envelope.candidates == ()


def test_http_ステータス表はエラーコードの全値を網羅し_openapi_の列挙と一致する() -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.1**
    """
    assert set(HTTP_STATUS_BY_ERROR_CODE) == set(ErrorCode)
    assert {code.value for code in HTTP_STATUS_BY_ERROR_CODE} == OPENAPI_ERROR_CODES
    assert all(400 <= status <= 599 for status in HTTP_STATUS_BY_ERROR_CODE.values())


@given(
    code=error_codes,
    message=messages,
    job_id=job_ids,
    errors=error_lists,
    parent_state=parent_states,
)
def test_job_id_は発行済みのときだけ本文に含まれる(
    code, message, job_id, errors, parent_state
) -> None:
    """Property 7: エラー応答の共通形式と retryable の対応は一貫する。

    **Validates: Requirements 14.1**
    """
    body = build_error(code, message, job_id=job_id, errors=errors, parent_state=parent_state)
    response_body = error_response_body(ApiError(body))
    if job_id is None:
        assert response_body.get("job_id") is None
    else:
        assert response_body["job_id"] == job_id
