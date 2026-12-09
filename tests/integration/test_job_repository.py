"""DynamoJobRepository の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.domain.enums import GenerationMode, JobStatus, MessageType, WarningKind
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    StyleParameters,
    Warning,
)
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository

TABLE_NAME = "message-api-test"
CLIENT = "client-a"
OWNER = "owner-1"
CREATED = datetime(2025, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)


@pytest.fixture
def table() -> Iterator[Any]:
    """cdk の data_stack と同じキーと GSI を持つテーブルを作る。"""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index,
                    "KeySchema": [
                        {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                        {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for index in ("GSI1", "GSI2")
            ],
        )
        yield resource.Table(TABLE_NAME)


@pytest.fixture
def repo(table: Any) -> DynamoJobRepository:
    return DynamoJobRepository(table)


def make_job(job_id: str = "job-1", created_at: datetime = CREATED) -> GenerationJob:
    return GenerationJob(
        job_id=job_id,
        api_client_id=CLIENT,
        owner_id=OWNER,
        status=JobStatus.SUCCEEDED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(candidate_count=2),
        style_parameters=StyleParameters("casual", "polite", "short", "few", 2, "ja"),
        created_at=created_at,
        updated_at=created_at,
    )


def make_candidate(candidate_id: str, body: str = "本文") -> Candidate:
    return Candidate(
        candidate_id=candidate_id,
        body=body,
        hashtags=("#a", "#b"),
        length=len(body),
        warnings=(
            Warning(
                kind=WarningKind.LENGTH_EXCEEDED,
                message="超過",
                details={"limit": 280, "ratio": 1.5},
            ),
        ),
    )


def test_job_round_trip(repo: DynamoJobRepository) -> None:
    job = make_job()
    repo.put_job(CLIENT, OWNER, job, ttl_days=30)
    assert repo.get_job("job-1", CLIENT) == job


def test_job_resave_overwrites(repo: DynamoJobRepository) -> None:
    repo.put_job(CLIENT, OWNER, make_job(), ttl_days=30)
    updated = GenerationJob(**{**make_job().__dict__, "status": JobStatus.FAILED})
    repo.put_job(CLIENT, OWNER, updated, ttl_days=30)
    assert repo.get_job("job-1", CLIENT) == updated


def test_candidate_round_trip_and_metadata(repo: DynamoJobRepository) -> None:
    cand = make_candidate("cand-1")
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-1",
        [cand],
        event_ref="ev-1",
        platform="x",
        created_at=CREATED,
        ttl_days=30,
    )
    stored = repo.get_candidate("cand-1", CLIENT)
    assert stored is not None
    assert stored.candidate == cand
    assert (stored.job_id, stored.owner_id, stored.platform) == ("job-1", OWNER, "x")
    assert stored.event_ref == "ev-1"
    assert stored.created_at == CREATED


def test_other_client_and_unknown_ids_return_none(repo: DynamoJobRepository) -> None:
    repo.put_job(CLIENT, OWNER, make_job(), ttl_days=30)
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-1",
        [make_candidate("cand-1")],
        event_ref=None,
        platform="x",
        created_at=CREATED,
        ttl_days=30,
    )
    assert repo.get_job("job-1", "client-b") is None
    assert repo.get_candidate("cand-1", "client-b") is None
    assert repo.get_job("nope", CLIENT) is None
    assert repo.get_candidate("nope", CLIENT) is None


def test_soft_deleted_items_return_none(repo: DynamoJobRepository, table: Any) -> None:
    repo.put_job(CLIENT, OWNER, make_job(), ttl_days=30)
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-1",
        [make_candidate("cand-1"), make_candidate("cand-2")],
        event_ref=None,
        platform="x",
        created_at=CREATED,
        ttl_days=30,
    )
    mark = {":d": "2025-01-03T00:00:00.000000Z"}
    for key in (
        keys.job_keys(CLIENT, OWNER, "job-1", CREATED),
        keys.candidate_keys(CLIENT, OWNER, "cand-1", CREATED),
    ):
        table.update_item(
            Key={"PK": key["PK"], "SK": key["SK"]},
            UpdateExpression="SET deleted_at = :d",
            ExpressionAttributeValues=mark,
        )
    assert repo.get_job("job-1", CLIENT) is None
    assert repo.get_candidate("cand-1", CLIENT) is None
    assert [s.candidate.candidate_id for s in repo.list_job_candidates(CLIENT, OWNER, "job-1")] == [
        "cand-2"
    ]


def test_ttl_and_keys_are_stored(repo: DynamoJobRepository, table: Any) -> None:
    repo.put_job(CLIENT, OWNER, make_job(), ttl_days=30)
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-1",
        [make_candidate("cand-1")],
        event_ref="ev-1",
        platform="x",
        created_at=CREATED,
        ttl_days=30,
    )
    expected_ttl = int((CREATED + timedelta(days=30)).timestamp())
    job_item = table.get_item(Key=_pk_sk(keys.job_keys(CLIENT, OWNER, "job-1", CREATED)))["Item"]
    cand_keys = keys.candidate_keys(CLIENT, OWNER, "cand-1", CREATED, "ev-1")
    cand_item = table.get_item(Key=_pk_sk(cand_keys))["Item"]
    assert job_item["ttl"] == expected_ttl
    assert cand_item["ttl"] == expected_ttl
    assert job_item["GSI1PK"] == "JOB#job-1"
    assert cand_item["GSI1PK"] == "CAND#cand-1"
    assert cand_item["GSI2PK"] == f"CLIENT#{CLIENT}#OWNER#{OWNER}#EVENT#ev-1"
    assert "deleted_at" not in job_item


def test_list_job_candidates_filters_by_job_and_orders_by_creation(
    repo: DynamoJobRepository,
) -> None:
    later = CREATED + timedelta(seconds=5)
    common: dict[str, Any] = {"event_ref": None, "platform": "x", "ttl_days": 30}
    repo.put_candidates(
        CLIENT, OWNER, "job-2", [make_candidate("c-late")], created_at=later, **common
    )
    repo.put_candidates(
        CLIENT,
        OWNER,
        "job-1",
        [make_candidate("c-b"), make_candidate("c-a")],
        created_at=CREATED,
        **common,
    )
    repo.put_candidates(
        CLIENT, "owner-2", "job-1", [make_candidate("c-other")], created_at=CREATED, **common
    )
    got = [s.candidate.candidate_id for s in repo.list_job_candidates(CLIENT, OWNER, "job-1")]
    assert got == ["c-a", "c-b"]  # 同時刻なら Candidate_ID 順
    assert repo.list_job_candidates(CLIENT, OWNER, "none") == []


def test_created_at_is_fixed_width_utc_and_sortable() -> None:
    jst = timezone(timedelta(hours=9))
    a = keys.format_created_at(datetime(2025, 1, 1, 9, 0, 0, tzinfo=jst))
    b = keys.format_created_at(datetime(2025, 1, 1, 0, 0, 0, 1, tzinfo=UTC))
    assert a == "2025-01-01T00:00:00.000000Z"
    assert len(a) == len(b) == 27
    assert a < b
    with pytest.raises(ValueError):
        keys.format_created_at(datetime(2025, 1, 1))


def _pk_sk(key: dict[str, str]) -> dict[str, str]:
    return {"PK": key["PK"], "SK": key["SK"]}
