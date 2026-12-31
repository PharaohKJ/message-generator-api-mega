"""Job_ID による Generation_Job 取得の単体テスト。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from message_api.app.job_query import get_generation_job
from message_api.app.ports import StoredCandidate
from message_api.domain.enums import ErrorCode, GenerationMode, JobStatus, WarningKind
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    Project,
    Scope,
    StyleParameters,
    Warning,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)
SCOPE = Scope("client", "owner")
PID = "prj_1"
ENVELOPE_KEYS = {
    "job_id",
    "parent_job_id",
    "project_id",
    "event_id",
    "status",
    "generation_mode",
    "platform",
    "instruction",
    "style_parameters",
    "proofread_level",
    "reference_messages",
    "candidates",
    "warnings",
    "context",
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
        project_id=PID,
        status=status,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(instruction="告知する", event_id="evt_1"),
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
        project_id=PID,
        job_id="j1",
        platform="x",
        generation_mode=GenerationMode.GENERATE,
        created_at=T0,
    )


class FakeRepo:
    """JobRepository の取得系だけを持つ簡易なフェイク。"""

    def __init__(self, jobs: list[GenerationJob], stored: list[StoredCandidate]) -> None:
        self._jobs = {j.job_id: j for j in jobs}
        self._stored = stored
        # list_job_candidates に渡された Job の作成日時（読む範囲を狭めるため）
        self.candidate_reads: list[datetime | None] = []

    def get_job(self, scope: Scope, project_id: str, job_id: str) -> GenerationJob | None:
        job = self._jobs.get(job_id)
        if job is None or job.api_client_id != scope.client_id or job.owner_id != scope.owner_id:
            return None
        return job if job.project_id == project_id else None

    def list_job_candidates(
        self, scope: Scope, project_id: str, job_id: str, *, created_at: datetime | None = None
    ) -> list[StoredCandidate]:
        self.candidate_reads.append(created_at)
        return [s for s in self._stored if s.job_id == job_id]


class FakeProjects:
    """Project の取得だけを持つフェイク。``alive`` に入れた Project だけが存在する。"""

    def __init__(self, alive: tuple[str, ...] = (PID,)) -> None:
        self.alive = alive

    def get_project(self, scope: Scope, project_id: str) -> Project | None:
        if project_id not in self.alive or scope.client_id != "client":
            return None
        return Project(project_id, "p", (), 1, T0, T0)


def _get(repo: FakeRepo, job_id: str = "j1", projects: FakeProjects | None = None):  # noqa: ANN202
    return get_generation_job(repo, projects or FakeProjects(), SCOPE, PID, job_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.PROCESSING])
def test_未完了の_job_は_200_で空の_candidate_を返す(status: JobStatus) -> None:
    response = _get(FakeRepo([_job(status)], [_stored("c1")]))
    assert response.status == 200
    assert response.body["status"] == status.value
    assert response.body["candidates"] == []
    assert response.body["warnings"] == []
    assert response.body["error"] is None


def test_succeeded_は保存順の_candidate_と警告を返す() -> None:
    job = _job(JobStatus.SUCCEEDED, warnings=(JOB_WARNING,))
    repo = FakeRepo([job], [_stored("c2"), _stored("c1"), _stored("c3")])
    response = _get(repo)
    assert response.status == 200
    assert repo.candidate_reads == [job.created_at]  # Job の前後だけを読む
    assert [c["candidate_id"] for c in response.body["candidates"]] == ["c2", "c1", "c3"]
    assert response.body["candidates"][0]["body"] == "本文c2"
    assert response.body["warnings"] == [JOB_WARNING.to_dict()]
    assert response.body["error"] is None
    assert (response.body["project_id"], response.body["event_id"]) == (PID, "evt_1")
    assert response.body["instruction"] == "告知する"


def test_failed_は_エラーのコードと_retryable_を保ち_candidate_は空() -> None:
    error = build_error(ErrorCode.MODEL_UNAVAILABLE, "利用不可", job_id="j1")
    response = _get(FakeRepo([_job(JobStatus.FAILED, error=error)], []))
    assert response.status == 200
    assert response.body["status"] == "failed"
    assert response.body["candidates"] == []
    assert response.body["error"]["error_code"] == "model_unavailable"
    assert response.body["error"]["retryable"] is True


def test_failed_では_candidate_が残っていても返さない() -> None:
    error = build_error(ErrorCode.TIMEOUT, "タイムアウト", job_id="j1")
    response = _get(FakeRepo([_job(JobStatus.FAILED, error=error)], [_stored("c1")]))
    assert response.body["candidates"] == []
    assert response.body["error"]["error_code"] == "timeout"


def _not_found_body(repo: FakeRepo, job_id: str, projects: FakeProjects | None = None):  # noqa: ANN202
    with pytest.raises(ApiError) as info:
        _get(repo, job_id, projects)
    return info.value.http_status, info.value.error.to_dict()


def test_存在しない_他の_client_他の_project_削除済みの_project_は同じ_404_になる() -> None:
    other_client = replace(_job(JobStatus.SUCCEEDED), job_id="j2", api_client_id="other")
    other_project = replace(_job(JobStatus.SUCCEEDED), job_id="j3", project_id="prj_2")
    repo = FakeRepo([_job(JobStatus.SUCCEEDED), other_client, other_project], [])
    missing = _not_found_body(repo, "nope")
    foreign = _not_found_body(repo, "j2")
    elsewhere = _not_found_body(repo, "j3")
    assert missing[0] == 404
    assert missing[1]["error_code"] == "not_found"
    assert missing[1]["retryable"] is False
    assert missing == foreign == elsewhere
    # Project が削除されていれば、Job が存在していても 404
    gone = _not_found_body(repo, "j1", FakeProjects(alive=()))
    assert gone[0] == 404 and gone[1]["error_code"] == "not_found"


def test_envelope_は_openapi_の項目をすべて持つ() -> None:
    response = _get(FakeRepo([_job(JobStatus.SUCCEEDED)], [_stored("c1")]))
    assert set(response.body) == ENVELOPE_KEYS
