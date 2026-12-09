"""DynamoJobRepository の区分と論理削除の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from message_api.domain.enums import JobStatus
from message_api.domain.models import GenerationJob
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.test_job_repository import (
    CLIENT,
    CREATED,
    OWNER,
    make_candidate,
    make_job,
)

OTHER_CLIENT = "client-b"
OTHER_OWNER = "owner-2"
DELETED = CREATED + timedelta(hours=1)


def save(
    repo: DynamoJobRepository,
    job_id: str,
    candidate_ids: list[str],
    *,
    client: str = CLIENT,
    owner: str = OWNER,
    created_at: datetime = CREATED,
    status: JobStatus = JobStatus.SUCCEEDED,
) -> None:
    job = make_job(job_id, created_at)
    job = GenerationJob(**{**job.__dict__, "status": status})
    repo.put_job(client, owner, job, ttl_days=30)
    repo.put_candidates(
        client,
        owner,
        job_id,
        [make_candidate(c) for c in candidate_ids],
        event_ref=None,
        platform="x",
        created_at=created_at,
        ttl_days=30,
    )


def test_partition_by_client_and_owner(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"])
    save(repo, "job-2", ["c-2"], client=OTHER_CLIENT, owner=OWNER)
    # 他の API_Client は同じ Owner_ID でも、Job も Candidate も見えない
    assert repo.get_job("job-1", OTHER_CLIENT) is None
    assert repo.get_candidate("c-1", OTHER_CLIENT) is None
    assert repo.get_job("job-2", CLIENT) is None
    assert repo.get_candidate("c-2", CLIENT) is None
    assert repo.get_job("job-1", CLIENT) is not None
    # 一覧は呼び出し元の組に限られる
    assert [s.candidate.candidate_id for s in repo.list_job_candidates(CLIENT, OWNER, "job-1")] == [
        "c-1"
    ]
    assert repo.list_job_candidates(OTHER_CLIENT, OWNER, "job-1") == []
    assert repo.list_job_candidates(CLIENT, OTHER_OWNER, "job-1") == []


def test_owner_deletion_hides_everything(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1", "c-2"])
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 3
    assert repo.get_job("job-1", CLIENT) is None
    assert repo.get_candidate("c-1", CLIENT) is None
    assert repo.get_candidate("c-2", CLIENT) is None
    assert repo.list_job_candidates(CLIENT, OWNER, "job-1") == []


def test_deletion_includes_queued_and_processing_jobs(repo: DynamoJobRepository) -> None:
    save(repo, "job-q", [], status=JobStatus.QUEUED)
    save(repo, "job-p", ["c-p"], status=JobStatus.PROCESSING)
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 3
    assert repo.get_job("job-q", CLIENT) is None
    assert repo.get_job("job-p", CLIENT) is None
    assert repo.get_candidate("c-p", CLIENT) is None


def test_items_created_after_acceptance_remain(repo: DynamoJobRepository) -> None:
    accepted = CREATED + timedelta(minutes=10)
    save(repo, "job-old", ["c-old"], created_at=CREATED)
    save(repo, "job-new", ["c-new"], created_at=accepted + timedelta(seconds=1))
    count = repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED, as_of=accepted)
    assert count == 2
    assert repo.get_job("job-old", CLIENT) is None
    assert repo.get_candidate("c-old", CLIENT) is None
    assert repo.get_job("job-new", CLIENT) is not None
    assert repo.get_candidate("c-new", CLIENT) is not None
    assert len(repo.list_job_candidates(CLIENT, OWNER, "job-new")) == 1


def test_item_created_exactly_at_acceptance_is_deleted(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"], created_at=CREATED)
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED, as_of=CREATED) == 2


def test_other_owner_and_other_client_unaffected(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"])
    save(repo, "job-2", ["c-2"], owner=OTHER_OWNER)
    save(repo, "job-3", ["c-3"], client=OTHER_CLIENT, owner=OWNER)
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 2
    assert repo.get_job("job-2", CLIENT) is not None
    assert repo.get_candidate("c-2", CLIENT) is not None
    assert repo.get_job("job-3", OTHER_CLIENT) is not None
    assert repo.get_candidate("c-3", OTHER_CLIENT) is not None


def test_deletion_without_data_returns_zero(repo: DynamoJobRepository) -> None:
    assert repo.mark_owner_deleted(CLIENT, "nobody", deleted_at=DELETED) == 0


def test_repeated_deletion_is_idempotent(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"])
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 2
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 0


def test_deletion_follows_pagination(repo: DynamoJobRepository, table: Any) -> None:
    # 1 回の Query の上限（1MB）を超えるよう、大きな本文の Candidate を多数保存する
    big = "あ" * 3000
    candidates = [make_candidate(f"c-{i:04d}", body=big) for i in range(400)]
    repo.put_job(CLIENT, OWNER, make_job("job-big"), ttl_days=30)
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-big",
        candidates,
        event_ref=None,
        platform="x",
        created_at=CREATED,
        ttl_days=30,
    )
    probe = table.query(
        KeyConditionExpression="PK = :p",
        ExpressionAttributeValues={":p": f"CLIENT#{CLIENT}#OWNER#{OWNER}"},
    )
    assert "LastEvaluatedKey" in probe  # 複数ページになることの確認
    assert repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED) == 401
    assert repo.list_job_candidates(CLIENT, OWNER, "job-big") == []
    assert repo.get_candidate("c-0399", CLIENT) is None
    assert repo.get_job("job-big", CLIENT) is None


def test_mark_candidates_hidden(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1", "c-2"])
    assert repo.mark_candidates_hidden(CLIENT, OWNER, ["c-1", "missing"], hidden_at=DELETED) == 1
    assert repo.get_candidate("c-1", CLIENT) is None
    assert repo.get_candidate("c-2", CLIENT) is not None
    assert [s.candidate.candidate_id for s in repo.list_job_candidates(CLIENT, OWNER, "job-1")] == [
        "c-2"
    ]
    assert repo.get_job("job-1", CLIENT) is not None


def test_mark_candidates_hidden_ignores_other_client_and_owner(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"])
    assert repo.mark_candidates_hidden(OTHER_CLIENT, OWNER, ["c-1"], hidden_at=DELETED) == 0
    assert repo.mark_candidates_hidden(CLIENT, OTHER_OWNER, ["c-1"], hidden_at=DELETED) == 0
    assert repo.get_candidate("c-1", CLIENT) is not None


def test_not_found_looks_the_same_for_all_causes(repo: DynamoJobRepository) -> None:
    save(repo, "job-1", ["c-1"])
    save(repo, "job-2", ["c-2"], client=OTHER_CLIENT)
    repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=DELETED)
    # 存在しない、他の API_Client に属する、論理削除済みは、どれも None
    assert repo.get_job("unknown", CLIENT) is None
    assert repo.get_job("job-2", CLIENT) is None
    assert repo.get_job("job-1", CLIENT) is None
