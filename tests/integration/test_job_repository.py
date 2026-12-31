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


class _RecordingTable:
    """``query`` の引数を記録するテーブル。処理は moto のテーブルに任せる。"""

    def __init__(self, real: Any) -> None:
        self._real = real
        self.queries: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> Any:
        self.queries.append(dict(kwargs))
        return self._real.query(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def test_job_の作成日時を渡すと_その前後だけを読み_同じ_candidate_を返す(table: Any) -> None:
    recording = _RecordingTable(table)
    repo = DynamoJobRepository(recording, cursor_secret=b"s" * 32)
    # 同じ Project の別の Job（前後に離れた時刻）と、同じ Job の 3 件（1 マイクロ秒ずつずらす）
    put_candidates(
        repo, [make_candidate("c-before")], job_id="job-0", created_at=CREATED - timedelta(hours=1)
    )
    put_candidates(
        repo, [make_candidate("c-after")], job_id="job-2", created_at=CREATED + timedelta(hours=1)
    )
    for offset, cid in enumerate(("c-0", "c-1", "c-2")):
        put_candidates(
            repo, [make_candidate(cid)], created_at=CREATED + timedelta(microseconds=offset)
        )
    recording.queries.clear()
    narrowed = repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1", created_at=CREATED)
    assert [s.candidate.candidate_id for s in narrowed] == ["c-0", "c-1", "c-2"]
    assert narrowed == repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1")
    # 範囲を狭めた Query は、別の Job の Candidate を読まない（フィルタを外して同じキー条件で
    # 読むと、この Job の 3 件だけが入る）
    response = table.query(
        **{k: v for k, v in recording.queries[0].items() if k != "FilterExpression"}
    )
    assert [item["job_id"] for item in response["Items"]] == ["job-1"] * 3


def test_candidate_の_query_は強い整合性で読む(table: Any) -> None:
    recording = _RecordingTable(table)
    repo = DynamoJobRepository(recording, cursor_secret=b"s" * 32)
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    put_candidates(repo, [make_candidate("cand-1")])
    repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1")
    repo.list_job_candidates(SCOPE, PROJECT_ID, "job-1", created_at=CREATED)
    repo.list_candidates_for_jobs(SCOPE, PROJECT_ID, ["job-1", "job-none"], limit=10)
    repo.search_candidates(SCOPE, PROJECT_ID, limit=10)
    base_table = [q for q in recording.queries if "IndexName" not in q]
    assert len(base_table) == 5
    assert all(q.get("ConsistentRead") is True for q in base_table)


def test_祖先の_candidate_は_job_の作成日時で読む範囲を狭める(table: Any) -> None:
    recording = _RecordingTable(table)
    repo = DynamoJobRepository(recording, cursor_secret=b"s" * 32)
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    put_candidates(repo, [make_candidate("cand-1")])
    put_candidates(
        repo, [make_candidate("cand-x")], job_id="job-x", created_at=CREATED + timedelta(days=1)
    )
    found = repo.list_candidates_for_jobs(SCOPE, PROJECT_ID, ["job-1", "job-x"], limit=10)
    # job-x は Job がない（保持期間を過ぎたなど）ので、Project 全体から探す
    assert [s.candidate.candidate_id for s in found] == ["cand-x", "cand-1"]
    candidate_queries = [q for q in recording.queries if "IndexName" not in q]
    conditions = [q["KeyConditionExpression"].get_expression() for q in candidate_queries]
    assert [c["values"][1].expression_operator for c in conditions] == ["BETWEEN", "begins_with"]


def test_created_at_is_fixed_width_utc_and_sortable() -> None:
    jst = timezone(timedelta(hours=9))
    a = keys.format_created_at(datetime(2025, 1, 1, 9, 0, 0, tzinfo=jst))
    b = keys.format_created_at(datetime(2025, 1, 1, 0, 0, 0, 1, tzinfo=UTC))
    assert a == "2025-01-01T00:00:00.000000Z"
    assert len(a) == len(b) == 27
    assert a < b
    with pytest.raises(ValueError):
        keys.format_created_at(datetime(2025, 1, 1))
