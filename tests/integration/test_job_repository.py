"""DynamoJobRepository の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest

from message_api.domain.enums import JobStatus
from message_api.domain.models import GenerationJob, Scope
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.job_support import (
    CLIENT,
    CREATED,
    OWNER,
    PROJECT_ID,
    SCOPE,
    make_candidate,
    make_job,
    put_candidates,
)


def test_job_round_trip(repo: DynamoJobRepository) -> None:
    job = make_job()
    repo.put_job(SCOPE, job, ttl_days=30)
    assert repo.get_job(SCOPE, PROJECT_ID, "job-1") == job


def test_job_resave_overwrites(repo: DynamoJobRepository) -> None:
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    updated = GenerationJob(**{**make_job().__dict__, "status": JobStatus.FAILED})
    repo.put_job(SCOPE, updated, ttl_days=30)
    assert repo.get_job(SCOPE, PROJECT_ID, "job-1") == updated


def test_candidate_round_trip_and_metadata(repo: DynamoJobRepository) -> None:
    cand = make_candidate("cand-1")
    put_candidates(repo, [cand], event_id="evt_1")
    stored = repo.get_candidate(SCOPE, PROJECT_ID, "cand-1")
    assert stored is not None
    assert stored.candidate == cand
    assert (stored.job_id, stored.owner_id, stored.platform) == ("job-1", OWNER, "x")
    assert (stored.project_id, stored.event_id) == (PROJECT_ID, "evt_1")
    assert stored.generation_mode is not None and stored.generation_mode.value == "generate"
    assert stored.created_at == CREATED


def test_get_is_scoped_to_client_owner_and_project(repo: DynamoJobRepository) -> None:
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    put_candidates(repo, [make_candidate("cand-1")])
    for scope, project_id in (
        (Scope("client-b", OWNER), PROJECT_ID),
        (Scope(CLIENT, "owner-2"), PROJECT_ID),
        (SCOPE, "prj_other"),
    ):
        assert repo.get_job(scope, project_id, "job-1") is None
        assert repo.get_candidate(scope, project_id, "cand-1") is None
    assert repo.get_job(SCOPE, PROJECT_ID, "nope") is None
    assert repo.get_candidate(SCOPE, PROJECT_ID, "nope") is None


def test_soft_deleted_items_return_none(repo: DynamoJobRepository, table: Any) -> None:
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    put_candidates(repo, [make_candidate("cand-1"), make_candidate("cand-2")])
    mark = {":d": "2025-01-03T00:00:00.000000Z"}
    for key in (
        keys.job_keys(CLIENT, OWNER, PROJECT_ID, "job-1", CREATED),
        keys.candidate_keys(CLIENT, OWNER, PROJECT_ID, "cand-1", CREATED, None),
    ):
        table.update_item(
            Key={"PK": key["PK"], "SK": key["SK"]},
            UpdateExpression="SET deleted_at = :d",
            ExpressionAttributeValues=mark,
        )
    assert repo.get_job(SCOPE, PROJECT_ID, "job-1") is None
    assert repo.get_candidate(SCOPE, PROJECT_ID, "cand-1") is None
    listed = repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1")
    assert [s.candidate.candidate_id for s in listed] == ["cand-2"]


def test_ttl_and_keys_are_stored(repo: DynamoJobRepository, table: Any) -> None:
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    put_candidates(repo, [make_candidate("cand-1")], event_id="evt_1")
    expected_ttl = int((CREATED + timedelta(days=30)).timestamp())
    job_key = keys.job_keys(CLIENT, OWNER, PROJECT_ID, "job-1", CREATED)
    cand_key = keys.candidate_keys(CLIENT, OWNER, PROJECT_ID, "cand-1", CREATED, "evt_1")
    job_item = table.get_item(Key={"PK": job_key["PK"], "SK": job_key["SK"]})["Item"]
    cand_item = table.get_item(Key={"PK": cand_key["PK"], "SK": cand_key["SK"]})["Item"]
    assert job_item["ttl"] == expected_ttl
    assert cand_item["ttl"] == expected_ttl
    assert job_item["SK"].startswith(f"PD#{PROJECT_ID}#JOB#")
    assert cand_item["SK"].startswith(f"PD#{PROJECT_ID}#CAND#")
    assert job_item["GSI1PK"] == "JOB#job-1"
    assert cand_item["GSI1PK"] == "CAND#cand-1"
    assert cand_item["GSI2PK"] == f"CLIENT#{CLIENT}#OWNER#{OWNER}#P#{PROJECT_ID}#E#evt_1"
    assert "deleted_at" not in job_item


def test_candidate_without_event_uses_dash_in_gsi2(repo: DynamoJobRepository, table: Any) -> None:
    put_candidates(repo, [make_candidate("cand-1")])
    key = keys.candidate_keys(CLIENT, OWNER, PROJECT_ID, "cand-1", CREATED, None)
    item = table.get_item(Key={"PK": key["PK"], "SK": key["SK"]})["Item"]
    assert item["GSI2PK"].endswith(f"#P#{PROJECT_ID}#E#-")
    assert "event_id" not in item


def test_list_job_candidates_filters_by_job_and_orders_by_creation(
    repo: DynamoJobRepository,
) -> None:
    later = CREATED + timedelta(seconds=5)
    put_candidates(repo, [make_candidate("c-late")], job_id="job-2", created_at=later)
    put_candidates(repo, [make_candidate("c-b"), make_candidate("c-a")], job_id="job-1")
    put_candidates(
        repo, [make_candidate("c-other")], job_id="job-1", scope=Scope(CLIENT, "owner-2")
    )
    put_candidates(repo, [make_candidate("c-p2")], job_id="job-1", project_id="prj_other")
    listed = repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1")
    assert [s.candidate.candidate_id for s in listed] == ["c-a", "c-b"]  # 同時刻なら ID 順
    assert repo.list_job_candidates(SCOPE, PROJECT_ID, "none") == []


def test_created_at_is_fixed_width_utc_and_sortable() -> None:
    jst = timezone(timedelta(hours=9))
    a = keys.format_created_at(datetime(2025, 1, 1, 9, 0, 0, tzinfo=jst))
    b = keys.format_created_at(datetime(2025, 1, 1, 0, 0, 0, 1, tzinfo=UTC))
    assert a == "2025-01-01T00:00:00.000000Z"
    assert len(a) == len(b) == 27
    assert a < b
    with pytest.raises(ValueError):
        keys.format_created_at(datetime(2025, 1, 1))
