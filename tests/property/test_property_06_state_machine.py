"""Property 6: Generation_Job の状態遷移は許された向きだけに起きる。

**Validates: Requirements 2.3, 2.4**

状態は queued / processing / succeeded / failed のいずれか 1 つで、実際に変わるのは
queued→processing、queued→failed、processing→succeeded、processing→failed の 4 通りだけである。
succeeded と failed は終端で、failed から succeeded へ戻れない（要件 16.7）。
Job_ID と Candidate_ID は一意である（要件 2.1）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    can_transition,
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

ALLOWED = {
    (JobStatus.QUEUED, JobStatus.PROCESSING),
    (JobStatus.QUEUED, JobStatus.FAILED),
    (JobStatus.PROCESSING, JobStatus.SUCCEEDED),
    (JobStatus.PROCESSING, JobStatus.FAILED),
}
ALL_STATUSES = list(JobStatus)
TERMINAL = (JobStatus.SUCCEEDED, JobStatus.FAILED)
BASE_TIME = datetime(2025, 1, 1, tzinfo=UTC)

_STYLE = StyleParameters(
    tone="friendly",
    writing_style="polite",
    length="medium",
    emoji_amount="few",
    hashtag_count=2,
    output_language="ja",
)
_ERROR = ErrorBody(error_code=ErrorCode.TIMEOUT, message="タイムアウト", retryable=True)

statuses = st.sampled_from(ALL_STATUSES)
offsets = st.integers(min_value=0, max_value=10_000)


def _new_job(now: datetime = BASE_TIME) -> GenerationJob:
    return create_job(
        api_client_id="client-1",
        owner_id="owner-1",
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        job_input=JobInput(),
        style_parameters=_STYLE,
        now=now,
    )


def _job_in_status(status: JobStatus) -> GenerationJob:
    """許された経路をたどって、指定した状態の Job を作る。"""
    job = _new_job()
    if status is JobStatus.QUEUED:
        return job
    if status is JobStatus.FAILED:
        return mark_failed(job, now=BASE_TIME, error=_ERROR)
    job = mark_processing(job, now=BASE_TIME)
    if status is JobStatus.SUCCEEDED:
        job = mark_succeeded(job, now=BASE_TIME)
    return job


def _apply(job: GenerationJob, to: JobStatus, now: datetime) -> GenerationJob:
    """宛先に応じてエラーの有無をそろえて transition を呼ぶ。"""
    error = _ERROR if to is JobStatus.FAILED else None
    return transition(job, to, now=now, error=error)


class JobStateMachine(RuleBasedStateMachine):
    """任意の操作列を適用しても、状態遷移の規則が守られることを確かめる。

    **Validates: Requirements 2.3, 2.4**
    """

    def __init__(self) -> None:
        super().__init__()
        self.job = _new_job()
        self.created_at = self.job.created_at
        self.job_id = self.job.job_id
        self.clock = BASE_TIME

    def _tick(self, offset: int) -> datetime:
        self.clock = self.clock + timedelta(seconds=offset)
        return self.clock

    def _step(self, to: JobStatus, offset: int, operation) -> None:
        before = self.job
        now = self._tick(offset)
        if (before.status, to) in ALLOWED:
            after = operation(before, now)
            assert after.status is to
            self.job = after
        else:
            with pytest.raises(InvalidTransitionError):
                operation(before, now)
            # 失敗した遷移のあとも、元のオブジェクトは直前の状態のまま
            assert self.job is before
            assert before.status in ALL_STATUSES

    @rule(offset=offsets)
    def do_mark_processing(self, offset: int) -> None:
        self._step(JobStatus.PROCESSING, offset, lambda j, n: mark_processing(j, now=n))

    @rule(offset=offsets)
    def do_mark_succeeded(self, offset: int) -> None:
        self._step(JobStatus.SUCCEEDED, offset, lambda j, n: mark_succeeded(j, now=n))

    @rule(offset=offsets)
    def do_mark_failed(self, offset: int) -> None:
        self._step(JobStatus.FAILED, offset, lambda j, n: mark_failed(j, now=n, error=_ERROR))

    @rule(to=statuses, offset=offsets)
    def do_transition(self, to: JobStatus, offset: int) -> None:
        self._step(to, offset, lambda j, n: _apply(j, to, n))

    @invariant()
    def status_is_one_of_four(self) -> None:
        assert self.job.status in set(JobStatus)

    @invariant()
    def identity_is_stable(self) -> None:
        assert self.job.job_id == self.job_id
        assert self.job.created_at == self.created_at

    @invariant()
    def updated_at_not_before_created_at(self) -> None:
        assert self.job.updated_at >= self.job.created_at

    @invariant()
    def error_only_when_failed(self) -> None:
        assert (self.job.error is not None) == (self.job.status is JobStatus.FAILED)


TestJobStateMachine = JobStateMachine.TestCase
TestJobStateMachine.settings = settings(max_examples=100, stateful_step_count=20, deadline=None)


def test_new_job_is_queued() -> None:
    """新しい Generation_Job は常に queued である。

    **Validates: Requirements 2.4**
    """
    job = _new_job()
    assert job.status is JobStatus.QUEUED
    assert job.created_at == job.updated_at


@given(st.sampled_from(ALL_STATUSES), st.sampled_from(ALL_STATUSES), offsets)
def test_transition_only_in_allowed_direction(
    from_status: JobStatus, to: JobStatus, offset: int
) -> None:
    """任意の (from, to) について、許された 4 通りだけが成功し、他は拒否されて元は不変。

    **Validates: Requirements 2.3, 2.4**
    """
    job = _job_in_status(from_status)
    snapshot = job.to_dict()
    now = BASE_TIME + timedelta(seconds=offset)
    if (from_status, to) in ALLOWED:
        after = _apply(job, to, now)
        assert after.status is to
        assert after.job_id == job.job_id
        assert after.created_at == job.created_at
        assert after.updated_at == now
    else:
        with pytest.raises(InvalidTransitionError):
            _apply(job, to, now)
    # 元のオブジェクトはどちらの場合も変わらない
    assert job.status is from_status
    assert job.to_dict() == snapshot


@given(st.sampled_from(TERMINAL), statuses, offsets)
def test_terminal_states_reject_every_transition(
    from_status: JobStatus, to: JobStatus, offset: int
) -> None:
    """succeeded と failed からは、どの宛先への遷移も InvalidTransitionError になる。

    **Validates: Requirements 2.4**
    """
    job = _job_in_status(from_status)
    with pytest.raises(InvalidTransitionError):
        _apply(job, to, BASE_TIME + timedelta(seconds=offset))
    assert job.status is from_status


@given(offsets)
def test_failed_never_returns_to_succeeded(offset: int) -> None:
    """Sync_Timeout で failed にした後に生成が終わっても、succeeded には戻らない。

    **Validates: Requirements 2.4**（要件 16.7 に対応）
    """
    failed = _job_in_status(JobStatus.FAILED)
    now = BASE_TIME + timedelta(seconds=offset)
    with pytest.raises(InvalidTransitionError):
        mark_succeeded(failed, now=now)
    with pytest.raises(InvalidTransitionError):
        mark_processing(failed, now=now)
    assert failed.status is JobStatus.FAILED


@pytest.mark.parametrize("from_status", ALL_STATUSES)
@pytest.mark.parametrize("to_status", ALL_STATUSES)
def test_all_sixteen_pairs(from_status: JobStatus, to_status: JobStatus) -> None:
    """全 16 通りの (from, to) で、許可 4 通りと拒否 12 通りを確かめる。

    **Validates: Requirements 2.3, 2.4**
    """
    expected = (from_status, to_status) in ALLOWED
    assert can_transition(from_status, to_status) is expected
    job = _job_in_status(from_status)
    if expected:
        assert _apply(job, to_status, BASE_TIME).status is to_status
    else:
        with pytest.raises(InvalidTransitionError):
            _apply(job, to_status, BASE_TIME)
        assert job.status is from_status


def test_allowed_and_denied_counts() -> None:
    """許可は 4 通り、拒否は 12 通りである。

    **Validates: Requirements 2.4**
    """
    pairs = [(a, b) for a in ALL_STATUSES for b in ALL_STATUSES]
    assert sum(can_transition(a, b) for a, b in pairs) == 4
    assert sum(not can_transition(a, b) for a, b in pairs) == 12


@given(st.integers(min_value=100, max_value=2000))
def test_ids_are_unique(count: int) -> None:
    """多数回の発行で、Job_ID（new_job_id と create_job）と Candidate_ID が重複しない。

    **Validates: Requirements 2.1**
    """
    job_ids = [new_job_id() for _ in range(count)]
    job_ids += [_new_job().job_id for _ in range(count)]
    assert len(set(job_ids)) == len(job_ids)
    candidate_ids = [new_candidate_id() for _ in range(count)]
    assert len(set(candidate_ids)) == len(candidate_ids)
