"""停滞 Job の回収ワーカーのテスト（要件 24.8）。単体の判定と moto の結合。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from message_api.domain.enums import ErrorCode, GenerationMode, JobStatus
from message_api.domain.job_state import mark_processing, mark_succeeded
from message_api.domain.models import GenerationJob, JobInput, StyleParameters
from message_api.workers.stale_job_reaper import (
    find_stale_jobs,
    list_stale_candidates,
    reap,
)
from tests.integration.job_support import CLIENT, OWNER, PROJECT_ID, SCOPE, repo, table  # noqa: F401

NOW = datetime(2025, 1, 2, 3, 10, 0, tzinfo=UTC)
SYNC_TIMEOUT = 25


def _job(job_id: str, age_seconds: float, status: JobStatus = JobStatus.QUEUED) -> GenerationJob:
    created = NOW - timedelta(seconds=age_seconds)
    job = GenerationJob(
        job_id=job_id,
        api_client_id=CLIENT,
        owner_id=OWNER,
        project_id=PROJECT_ID,
        status=JobStatus.QUEUED,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(candidate_count=2),
        style_parameters=StyleParameters("casual", "polite", "short", "few", 2, "ja"),
        created_at=created,
        updated_at=created,
    )
    if status is JobStatus.PROCESSING:
        job = mark_processing(job, now=created)
    elif status is JobStatus.SUCCEEDED:
        job = mark_succeeded(mark_processing(job, now=created), now=created)
    return job


def test_find_stale_jobs_selects_old_unfinished_only() -> None:
    jobs = [
        _job("job_old_proc", 60, JobStatus.PROCESSING),
        _job("job_old_queued", 60, JobStatus.QUEUED),
        _job("job_fresh", 10, JobStatus.PROCESSING),
        _job("job_done", 600, JobStatus.SUCCEEDED),
    ]
    stale = find_stale_jobs(jobs, NOW, SYNC_TIMEOUT)
    assert {j.job_id for j in stale} == {"job_old_proc", "job_old_queued"}


def test_find_stale_jobs_respects_grace() -> None:
    jobs = [_job("job_a", 60, JobStatus.PROCESSING)]
    assert find_stale_jobs(jobs, NOW, SYNC_TIMEOUT, grace=timedelta(minutes=5)) == []


def test_reap_marks_failed_timeout_retryable(table, repo) -> None:  # noqa: F811
    stale = _job("job_stale", 120, JobStatus.PROCESSING)
    fresh = _job("job_fresh", 5, JobStatus.PROCESSING)
    done = _job("job_done", 900, JobStatus.SUCCEEDED)
    for job in (stale, fresh, done):
        repo.put_job(SCOPE, job, ttl_days=30)

    candidates = list_stale_candidates(table)
    assert {c.job.job_id for c in candidates} == {"job_stale", "job_fresh"}

    reaped = reap(
        repo,
        NOW,
        candidates=candidates,
        sync_timeout_seconds=SYNC_TIMEOUT,
        get_latest=lambda c: repo.get_job(c.scope, c.job.project_id, c.job.job_id),
    )
    assert reaped == ["job_stale"]
    result = repo.get_job(SCOPE, PROJECT_ID, "job_stale")
    assert result is not None
    assert result.status is JobStatus.FAILED
    assert result.error is not None
    assert result.error.error_code is ErrorCode.TIMEOUT
    assert result.error.retryable is True
    assert repo.get_job(SCOPE, PROJECT_ID, "job_fresh").status is JobStatus.PROCESSING  # type: ignore[union-attr]
    assert repo.get_job(SCOPE, PROJECT_ID, "job_done").status is JobStatus.SUCCEEDED  # type: ignore[union-attr]
    # 保持期間（ttl）が保たれる
    item = table.scan()["Items"]
    ttls = {i["job_id"]: int(i["ttl"]) for i in item if "job_id" in i and "#JOB#" in i["SK"]}
    expected = int((replace(stale).created_at + timedelta(days=30)).timestamp())
    assert ttls["job_stale"] == expected


def test_reap_skips_job_finished_meanwhile(table, repo) -> None:  # noqa: F811
    stale = _job("job_race", 120, JobStatus.PROCESSING)
    repo.put_job(SCOPE, stale, ttl_days=30)
    candidates = list_stale_candidates(table)
    # 回収の直前に生成が終わって succeeded になった
    repo.put_job(SCOPE, mark_succeeded(stale, now=NOW), ttl_days=30)
    reaped = reap(
        repo,
        NOW,
        candidates=candidates,
        sync_timeout_seconds=SYNC_TIMEOUT,
        get_latest=lambda c: repo.get_job(c.scope, c.job.project_id, c.job.job_id),
    )
    assert reaped == []
    assert repo.get_job(SCOPE, PROJECT_ID, "job_race").status is JobStatus.SUCCEEDED  # type: ignore[union-attr]
