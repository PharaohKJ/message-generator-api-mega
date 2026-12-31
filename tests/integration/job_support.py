"""Generation_Job と Candidate のテストで共有する部品（moto のテーブル、Scope、組み立て）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.domain.enums import GenerationMode, JobStatus, WarningKind
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    Project,
    Scope,
    StyleParameters,
    Warning,
)
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository

TABLE_NAME = "message-api-test"
CLIENT = "client-a"
OWNER = "owner-1"
SCOPE = Scope(CLIENT, OWNER)
PROJECT_ID = "prj_00000000000000000000000001"
CREATED = datetime(2025, 1, 2, 3, 4, 5, 123456, tzinfo=UTC)
SECRET = b"test-cursor-secret"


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
    return DynamoJobRepository(table, cursor_secret=SECRET)


@pytest.fixture
def projects(table: Any) -> DynamoProjectRepository:
    return DynamoProjectRepository(table, cursor_secret=SECRET)


def make_project(
    projects: DynamoProjectRepository,
    project_id: str = PROJECT_ID,
    scope: Scope = SCOPE,
    name: str = "夏祭り",
) -> Project:
    """Project を保存して返す。"""
    project = Project(project_id, name, (), 1, CREATED, CREATED)
    projects.create_project(scope, project, [])
    return project


def make_job(
    job_id: str = "job-1",
    created_at: datetime = CREATED,
    project_id: str = PROJECT_ID,
    scope: Scope = SCOPE,
    status: JobStatus = JobStatus.SUCCEEDED,
    event_id: str | None = None,
) -> GenerationJob:
    return GenerationJob(
        job_id=job_id,
        api_client_id=scope.client_id,
        owner_id=scope.owner_id,
        project_id=project_id,
        status=status,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(instruction="告知する", event_id=event_id, candidate_count=2),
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


def put_candidates(
    repo: DynamoJobRepository,
    candidates: list[Candidate],
    *,
    job_id: str = "job-1",
    project_id: str = PROJECT_ID,
    event_id: str | None = None,
    platform: str = "x",
    created_at: datetime = CREATED,
    scope: Scope = SCOPE,
    ttl_days: int = 30,
) -> None:
    repo.put_candidates(
        scope,
        project_id,
        job_id,
        candidates,
        event_id=event_id,
        platform=platform,
        generation_mode=GenerationMode.GENERATE,
        created_at=created_at,
        ttl_days=ttl_days,
    )
