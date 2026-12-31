"""生成の依頼ユースケースの、冪等性の待ち合わせと再送への応答の単体テスト（要件 15.3〜15.8）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.api.dispatcher import CallerContext
from message_api.api.validation import GenerationRequest
from message_api.app.job_creation import GenerationJobService, JobServiceConfig
from message_api.domain.enums import ErrorCode, GenerationMode, JobStatus
from message_api.domain.errors import ApiError, build_error
from message_api.domain.idempotency import IdemDecision, IdemOutcome
from message_api.domain.models import (
    GenerationJob,
    JobInput,
    Project,
    Scope,
    StyleParameters,
)

NOW = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
CALLER = CallerContext(api_client_id="client-1")
PID = "prj_1"


def make_job(status: JobStatus, **extra: Any) -> GenerationJob:
    return GenerationJob(
        job_id="job-1",
        api_client_id="client-1",
        owner_id="owner-1",
        project_id=PID,
        status=status,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(instruction="祭りを告知する"),
        style_parameters=StyleParameters("friendly", "polite", "medium", "few", 3, "ja"),
        created_at=NOW,
        updated_at=NOW,
        **extra,
    )


def request() -> GenerationRequest:
    return GenerationRequest(
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        instruction="祭りを告知する",
        candidate_count=3,
    )


def create(service: GenerationJobService, key: str | None = "key-1") -> Any:
    return service.create(CALLER, "owner-1", PID, key, request())


@dataclass
class FakeIdempotency:
    """``begin`` の戻り値を順に返す。"""

    decisions: list[IdemDecision]
    begin_calls: int = 0
    released: list[str] = field(default_factory=list)

    def begin(self, *args: Any, **kwargs: Any) -> IdemDecision:
        self.begin_calls += 1
        index = min(self.begin_calls - 1, len(self.decisions) - 1)
        return self.decisions[index]

    def release(self, client_id: str, key: str) -> None:
        self.released.append(key)


@dataclass
class FakeRepo:
    job: GenerationJob | None

    def get_job(self, scope: Scope, project_id: str, job_id: str) -> GenerationJob | None:
        return self.job

    def list_job_candidates(
        self, scope: Scope, project_id: str, job_id: str, *, created_at: datetime | None = None
    ) -> list[Any]:
        return []


class FakeProjects:
    """Project が存在することだけを返すフェイク。"""

    def get_project(self, scope: Scope, project_id: str) -> Project | None:
        return Project(project_id, "祭り", (), 1, NOW, NOW)

    def get_event(self, scope: Scope, project_id: str, event_id: str) -> None:
        return None


def make_service(
    decisions: list[IdemDecision], job: GenerationJob | None, sleeps: list[float]
) -> tuple[GenerationJobService, FakeIdempotency]:
    idem = FakeIdempotency(decisions)
    service = GenerationJobService(
        FakeRepo(job),  # type: ignore[arg-type]
        FakeProjects(),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        idem,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        config=JobServiceConfig(idempotency_wait_seconds=1.0, idempotency_poll_seconds=0.25),
        clock=lambda: NOW,
        sleep=sleeps.append,
    )
    return service, idem


PENDING = IdemDecision(IdemOutcome.IN_PROGRESS, status="queued")


def test_job_未紐付けの処理中は_紐付くまで待ってから同じ_job_id_で_202_を返す() -> None:
    sleeps: list[float] = []
    linked = IdemDecision(IdemOutcome.IN_PROGRESS, job_id="job-1", status="queued")
    service, idem = make_service([PENDING, PENDING, linked], make_job(JobStatus.QUEUED), sleeps)

    response = create(service)

    assert response.status == 202
    assert response.body["job_id"] == "job-1"
    assert response.body["status"] == "queued"
    assert idem.begin_calls == 3 and sleeps == [0.25, 0.25]


def test_紐付かないまま上限まで待つと_503_で再送を促す() -> None:
    sleeps: list[float] = []
    service, idem = make_service([PENDING], None, sleeps)

    with pytest.raises(ApiError) as raised:
        create(service)

    assert raised.value.error.error_code is ErrorCode.SERVICE_UNAVAILABLE
    assert raised.value.error.retryable is True
    assert sum(sleeps) == 1.0
    assert idem.released == []  # 先行のリクエストの記録は解放しない


def test_記録が処理中でも_job_が終わっていれば_200_で結果を返す() -> None:
    sleeps: list[float] = []
    stale = IdemDecision(IdemOutcome.IN_PROGRESS, job_id="job-1", status="queued")
    service, _ = make_service([stale], make_job(JobStatus.SUCCEEDED), sleeps)

    response = create(service)

    assert response.status == 200
    assert response.body["status"] == "succeeded"


def test_失敗済みの_job_への再送は同じエラーと_job_id_を返す() -> None:
    error = build_error(ErrorCode.LENGTH_LIMIT_UNMET, "超過", job_id="job-1")
    failed = replace(make_job(JobStatus.FAILED), error=error)
    replay = IdemDecision(IdemOutcome.REPLAY_FAILED, job_id="job-1", status="failed")
    service, _ = make_service([replay], failed, [])

    with pytest.raises(ApiError) as raised:
        create(service)

    assert raised.value.http_status == 422
    assert raised.value.error.job_id == "job-1"


def test_削除対象の_job_への再送は_404() -> None:
    deleted = IdemDecision(IdemOutcome.DELETED, job_id="job-1")
    service, _ = make_service([deleted], None, [])

    with pytest.raises(ApiError) as raised:
        create(service)

    assert raised.value.error.error_code is ErrorCode.NOT_FOUND


def test_idempotency_key_がなければ_begin_を呼ばず_再送の判定をしない() -> None:
    # 判定を呼ぶと FakeIdempotency.begin_calls が増える。キーなしでは、判定の前に入力の解決へ進み、
    # このフェイク（カタログなし）では AttributeError になる。判定を経由しないことを確かめる。
    service, idem = make_service([PENDING], None, [])
    with pytest.raises(AttributeError):
        create(service, key=None)
    assert idem.begin_calls == 0 and idem.released == []


def test_event_が見つからなければ_400_reference_not_found_でキーを保持しない() -> None:
    service, idem = make_service([PENDING], None, [])
    bad = GenerationRequest(
        generation_mode=GenerationMode.GENERATE, platform="x", instruction="a", event_id="evt_x"
    )
    with pytest.raises(ApiError) as raised:
        service.create(CALLER, "owner-1", PID, "key-1", bad)
    assert raised.value.error.error_code is ErrorCode.REFERENCE_NOT_FOUND
    assert idem.begin_calls == 0
