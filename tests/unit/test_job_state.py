"""job_state（状態機械と ID の発行）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import product

import pytest

from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
)
from message_api.domain.job_state import (
    InvalidTransitionError,
    create_job,
    mark_failed,
    mark_processing,
    mark_succeeded,
    new_candidate_id,
    new_job_id,
    transition,
)
from message_api.domain.models import ErrorBody, GenerationJob, JobInput, StyleParameters

T0 = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
T1 = T0 + timedelta(seconds=5)
ERROR = ErrorBody(error_code=ErrorCode.TIMEOUT, message="時間切れ", retryable=True)
ALLOWED = {
    (JobStatus.QUEUED, JobStatus.PROCESSING),
    (JobStatus.QUEUED, JobStatus.FAILED),
    (JobStatus.PROCESSING, JobStatus.SUCCEEDED),
    (JobStatus.PROCESSING, JobStatus.FAILED),
}


def _job() -> GenerationJob:
    return create_job(
        api_client_id="client-1",
        owner_id="owner-1",
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        job_input=JobInput(),
        style_parameters=StyleParameters("t", "w", "l", "e", 0, "ja"),
        now=T0,
        correlation_id="corr-1",
    )


def _in_status(status: JobStatus) -> GenerationJob:
    job = _job()
    if status is JobStatus.QUEUED:
        return job
    if status is JobStatus.PROCESSING:
        return mark_processing(job, now=T0)
    if status is JobStatus.SUCCEEDED:
        return mark_succeeded(mark_processing(job, now=T0), now=T0)
    return mark_failed(job, now=T0, error=ERROR)


def test_ids_are_unique_and_prefixed() -> None:
    job_ids = [new_job_id() for _ in range(5000)]
    cand_ids = [new_candidate_id() for _ in range(5000)]
    assert len(set(job_ids)) == 5000
    assert len(set(cand_ids)) == 5000
    assert all(i.startswith("job_") for i in job_ids)
    assert all(i.startswith("cand_") for i in cand_ids)


def test_create_job_is_queued() -> None:
    job = _job()
    assert job.status is JobStatus.QUEUED
    assert job.job_id.startswith("job_")
    assert job.created_at == job.updated_at == T0
    assert job.error is None
    assert job.correlation_id == "corr-1"


@pytest.mark.parametrize(("src", "dst"), sorted(ALLOWED))
def test_allowed_transitions(src: JobStatus, dst: JobStatus) -> None:
    job = _in_status(src)
    error = ERROR if dst is JobStatus.FAILED else None
    result = transition(job, dst, now=T1, error=error)
    assert result.status is dst
    assert result.updated_at == T1
    assert result.created_at == job.created_at
    assert result.error == error
    # 元のオブジェクトは変わらない
    assert job.status is src
    assert job.updated_at == T0


@pytest.mark.parametrize(
    ("src", "dst"),
    [p for p in product(JobStatus, JobStatus) if p not in ALLOWED],
)
def test_disallowed_transitions_raise(src: JobStatus, dst: JobStatus) -> None:
    job = _in_status(src)
    error = ERROR if dst is JobStatus.FAILED else None
    with pytest.raises(InvalidTransitionError):
        transition(job, dst, now=T1, error=error)
    assert isinstance(InvalidTransitionError(src, dst), ValueError)


def test_failed_requires_error() -> None:
    with pytest.raises(ValueError):
        transition(_job(), JobStatus.FAILED, now=T1)


def test_non_failed_rejects_error() -> None:
    with pytest.raises(ValueError):
        transition(_job(), JobStatus.PROCESSING, now=T1, error=ERROR)
    processing = _in_status(JobStatus.PROCESSING)
    with pytest.raises(ValueError):
        transition(processing, JobStatus.SUCCEEDED, now=T1, error=ERROR)


def test_succeeded_has_no_error() -> None:
    assert _in_status(JobStatus.SUCCEEDED).error is None


@pytest.mark.parametrize("terminal", [JobStatus.SUCCEEDED, JobStatus.FAILED])
def test_terminal_states_cannot_change(terminal: JobStatus) -> None:
    job = _in_status(terminal)
    with pytest.raises(InvalidTransitionError):
        mark_failed(job, now=T1, error=ERROR)
    with pytest.raises(InvalidTransitionError):
        mark_processing(job, now=T1)
    with pytest.raises(InvalidTransitionError):
        mark_succeeded(job, now=T1)
