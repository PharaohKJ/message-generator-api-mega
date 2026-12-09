"""リポジトリと冪等性ストアを同じテーブルで組み合わせた結合テスト（moto の DynamoDB）。

要件 15.8（同時に届いた同一リクエストで Generation_Job が 1 件だけ作られる）と、
要件 24.1（Generation_Job、Candidate、Idempotency_Key の保存先が 1 つのテーブルにある）を確かめる。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from message_api.domain.enums import JobStatus
from message_api.domain.idempotency import IdemOutcome
from message_api.domain.models import GenerationJob
from message_api.infra.idempotency_store import DynamoIdempotencyStore, idem_partition_key
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.test_job_repository import CLIENT, OWNER, make_candidate, make_job

KEY = "key-flow"
OP = "generate"
HASH = "hash-flow"
T0 = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def store(table: Any) -> DynamoIdempotencyStore:
    return DynamoIdempotencyStore(table)


def accept(
    store: DynamoIdempotencyStore, repo: DynamoJobRepository, job_id: str, now: datetime = T0
) -> tuple[IdemOutcome, str | None]:
    """リクエストの受付を模す。新規のときだけ Job と Candidate を保存し、記録に紐付ける。"""
    decision = store.begin(CLIENT, KEY, OP, HASH, now=now)
    if decision.outcome is not IdemOutcome.PROCEED:
        return decision.outcome, decision.job_id
    job = make_job(job_id, now)
    repo.put_job(CLIENT, OWNER, job, ttl_days=30)
    repo.put_candidates(
        CLIENT,
        OWNER,
        job_id,
        [make_candidate(f"cand-{job_id}")],
        event_ref=None,
        platform="x",
        created_at=now,
        ttl_days=30,
    )
    store.attach_job(CLIENT, KEY, job_id, now=now)
    return decision.outcome, job_id


def test_job_candidate_and_idempotency_record_share_one_table(
    store: DynamoIdempotencyStore, repo: DynamoJobRepository, table: Any
) -> None:
    accept(store, repo, "job-1")
    store.record_result(CLIENT, KEY, "job-1", "succeeded")

    assert repo.get_job("job-1", CLIENT) is not None
    assert repo.get_candidate("cand-job-1", CLIENT) is not None
    record = table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})["Item"]
    assert record["job_id"] == "job-1"
    # 3 種類の項目が同じテーブルに入っている
    items = table.scan()["Items"]
    assert len(items) == 3
    # Owner のパーティション（Job と Candidate）と、冪等性の記録のパーティション
    assert len({item["PK"] for item in items}) == 2
    assert idem_partition_key(CLIENT, KEY) in {item["PK"] for item in items}


def test_concurrent_identical_requests_create_single_job(
    store: DynamoIdempotencyStore, repo: DynamoJobRepository, table: Any
) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda i: accept(store, repo, f"job-{i}"), range(16)),
        )

    winners = [job_id for outcome, job_id in results if outcome is IdemOutcome.PROCEED]
    assert len(winners) == 1
    # 待たされた側が Job_ID を持つ場合は、勝者と同じ値になる
    assert all(
        job_id in (None, winners[0])
        for outcome, job_id in results
        if outcome is IdemOutcome.IN_PROGRESS
    )
    # 保存された Job は 1 件だけで、後続の再送も同じ Job_ID に結び付く
    stored = [repo.get_job(f"job-{i}", CLIENT) for i in range(16)]
    assert [job.job_id for job in stored if job is not None] == winners
    outcome, job_id = accept(store, repo, "job-late", T0 + timedelta(seconds=1))
    assert (outcome, job_id) == (IdemOutcome.IN_PROGRESS, winners[0])


def test_resend_after_success_returns_same_job_and_candidate_without_new_job(
    store: DynamoIdempotencyStore, repo: DynamoJobRepository
) -> None:
    accept(store, repo, "job-1")
    store.record_result(CLIENT, KEY, "job-1", "succeeded")

    outcome, job_id = accept(store, repo, "job-2", T0 + timedelta(minutes=5))

    assert (outcome, job_id) == (IdemOutcome.REPLAY_SUCCEEDED, "job-1")
    assert repo.get_job("job-2", CLIENT) is None
    stored = repo.list_job_candidates(CLIENT, OWNER, "job-1")
    assert [c.candidate.candidate_id for c in stored] == ["cand-job-1"]


def test_retryable_failure_creates_new_job_and_keeps_old_one(
    store: DynamoIdempotencyStore, repo: DynamoJobRepository
) -> None:
    accept(store, repo, "job-1")
    failed = GenerationJob(**{**make_job("job-1", T0).__dict__, "status": JobStatus.FAILED})
    repo.put_job(CLIENT, OWNER, failed, ttl_days=30)
    store.record_result(
        CLIENT, KEY, "job-1", "failed", http_status=503, error_code="busy", retryable=True
    )

    outcome, job_id = accept(store, repo, "job-2", T0 + timedelta(minutes=5))

    assert (outcome, job_id) == (IdemOutcome.PROCEED, "job-2")
    old, new = repo.get_job("job-1", CLIENT), repo.get_job("job-2", CLIENT)
    assert old is not None and old.status is JobStatus.FAILED
    assert new is not None
    # 以後の再送は新しい Job に結び付く
    assert accept(store, repo, "job-3", T0 + timedelta(minutes=6))[1] == "job-2"
