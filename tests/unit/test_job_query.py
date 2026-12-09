"""Job_ID による Generation_Job 取得の単体テスト。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from message_api.api.dispatcher import CallerContext
from message_api.app.job_query import get_generation_job
from message_api.app.ports import StoredCandidate
from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    WarningKind,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    StyleParameters,
    Warning,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)
CALLER = CallerContext(api_client_id="client")

ENVELOPE_KEYS = {
    "job_id",
    "parent_job_id",
    "status",
    "message_type",
    "generation_mode",
    "platform",
    "style_parameters",
    "proofread_level",
    "reference_messages",
    "candidates",
    "warnings",
    "error",
    "correlation_id",
    "created_at",
    "updated_at",
}

JOB_WARNING = Warning(kind=WarningKind.LENGTH_EXCEEDED, message="超過")


def _job(status: JobStatus, **kwargs: object) -> GenerationJob:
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
        **kwargs,  # type: ignore[arg-type]
    )


def _stored(candidate_id: str) -> StoredCandidate:
    return StoredCandidate(
        candidate=Candidate(
            candidate_id=candidate_id, body=f"本文{candidate_id}", hashtags=(), length=3
        ),
        client_id="client",
        owner_id="owner",
        job_id="j1",
        platform="x",
        created_at=T0,
    )


class FakeRepo:
    """JobRepository の取得系だけを持つ簡易なフェイク。"""

    def __init__(self, jobs: list[GenerationJob], stored: list[StoredCandidate]) -> None:
        self._jobs = {j.job_id: j for j in jobs}
        self._stored = stored
        self.deleted_owners: set[tuple[str, str]] = set()

    def get_job(self, job_id: str, client_id: str) -> GenerationJob | None:
        job = self._jobs.get(job_id)
        if job is None or job.api_client_id != client_id:
            return None
        if (client_id, job.owner_id) in self.deleted_owners:
            return None
        return job

    def list_job_candidates(
        self, client_id: str, owner_id: str, job_id: str
    ) -> list[StoredCandidate]:
        return [s for s in self._stored if s.job_id == job_id]


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.PROCESSING])
def test_未完了の_job_は_200_で空の_candidate_を返す(status: JobStatus) -> None:
    repo = FakeRepo([_job(status)], [_stored("c1")])
    response = get_generation_job(repo, CALLER, "j1")  # type: ignore[arg-type]
    assert response.status == 200
    assert response.body["status"] == status.value
    assert response.body["candidates"] == []
    assert response.body["warnings"] == []
    assert response.body["error"] is None


def test_succeeded_は保存順の_candidate_と警告を返す() -> None:
    job = _job(JobStatus.SUCCEEDED, warnings=(JOB_WARNING,))
    repo = FakeRepo([job], [_stored("c2"), _stored("c1"), _stored("c3")])
    response = get_generation_job(repo, CALLER, "j1")  # type: ignore[arg-type]
    assert response.status == 200
    assert [c["candidate_id"] for c in response.body["candidates"]] == ["c2", "c1", "c3"]
    assert response.body["candidates"][0]["body"] == "本文c2"
    assert response.body["warnings"] == [JOB_WARNING.to_dict()]
    assert response.body["error"] is None


def test_failed_は_エラーのコードと_retryable_を保ち_candidate_は空() -> None:
    error = build_error(ErrorCode.MODEL_UNAVAILABLE, "利用不可", job_id="j1")
    repo = FakeRepo([_job(JobStatus.FAILED, error=error)], [])
    response = get_generation_job(repo, CALLER, "j1")  # type: ignore[arg-type]
    assert response.status == 200
    assert response.body["status"] == "failed"
    assert response.body["candidates"] == []
    assert response.body["error"]["error_code"] == "model_unavailable"
    assert response.body["error"]["retryable"] is True


def test_failed_では_candidate_が残っていても返さない() -> None:
    error = build_error(ErrorCode.TIMEOUT, "タイムアウト", job_id="j1")
    repo = FakeRepo([_job(JobStatus.FAILED, error=error)], [_stored("c1")])
    response = get_generation_job(repo, CALLER, "j1")  # type: ignore[arg-type]
    assert response.body["candidates"] == []
    assert response.body["error"]["error_code"] == "timeout"


def _not_found_body(repo: FakeRepo, job_id: str) -> tuple[int, dict]:
    with pytest.raises(ApiError) as info:
        get_generation_job(repo, CALLER, job_id)  # type: ignore[arg-type]
    return info.value.http_status, info.value.error.to_dict()


def test_存在しない_他の_client_論理削除済みは同じ_404_になる() -> None:
    other = replace(_job(JobStatus.SUCCEEDED), job_id="j2", api_client_id="other")
    deleted = replace(_job(JobStatus.SUCCEEDED), job_id="j3", owner_id="gone")
    repo = FakeRepo([_job(JobStatus.SUCCEEDED), other, deleted], [])
    repo.deleted_owners.add(("client", "gone"))

    missing = _not_found_body(repo, "nope")
    foreign = _not_found_body(repo, "j2")
    soft_deleted = _not_found_body(repo, "j3")

    assert missing[0] == 404
    assert missing == foreign == soft_deleted
    assert missing[1]["error_code"] == "not_found"
    assert missing[1]["retryable"] is False


def test_envelope_は_openapi_の項目をすべて持つ() -> None:
    repo = FakeRepo([_job(JobStatus.SUCCEEDED)], [_stored("c1")])
    response = get_generation_job(repo, CALLER, "j1")  # type: ignore[arg-type]
    assert set(response.body) == ENVELOPE_KEYS
