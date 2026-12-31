"""削除ワーカーのテストで共有する部品。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from message_api.domain.enums import JobStatus
from message_api.domain.models import Document, Event, GenerationJob, InfoItem, Project, Scope
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.job_support import (
    PROJECT_ID,
    SCOPE,
    make_candidate,
    make_job,
    put_candidates,
)

NOW = datetime(2025, 6, 1, 0, 0, 0, tzinfo=UTC)


def save_job(
    repo: DynamoJobRepository,
    job_id: str,
    created: datetime,
    *,
    scope: Scope = SCOPE,
    project_id: str = PROJECT_ID,
    event_id: str | None = None,
    status: JobStatus = JobStatus.SUCCEEDED,
    candidates: int = 1,
    body: str = "本文",
    ttl_days: int = 30,
) -> None:
    """Job と Candidate を保存する（Candidate の ID は ``<job_id>-c<n>``）。"""
    job = GenerationJob(
        **{
            **make_job(job_id, created, project_id, scope, status, event_id).__dict__,
        }
    )
    repo.put_job(scope, job, ttl_days=ttl_days)
    put_candidates(
        repo,
        [make_candidate(f"{job_id}-c{i}", body=body) for i in range(candidates)],
        job_id=job_id,
        project_id=project_id,
        event_id=event_id,
        created_at=created,
        scope=scope,
        ttl_days=ttl_days,
    )


def data_item_count(table: Any) -> int:
    """Job と Candidate の項目の数を数える。"""
    count = 0
    kwargs: dict[str, Any] = {"ProjectionExpression": "PK, SK"}
    while True:
        response = table.scan(**kwargs)
        count += sum(
            1
            for i in response["Items"]
            if keys.JOB_SK_MARKER in i["SK"] or keys.CANDIDATE_SK_MARKER in i["SK"]
        )
        if "LastEvaluatedKey" not in response:
            return count
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


def populate_project(
    projects: DynamoProjectRepository,
    project_id: str,
    *,
    scope: Scope = SCOPE,
    tags: tuple[str, ...] = ("夏",),
    event_id: str | None = "evt_1",
    event_tags: tuple[str, ...] = ("前夜祭",),
) -> None:
    """Project（Tag つき）と Event、Info、Document を作る。"""
    at = NOW - timedelta(days=2)
    projects.create_project(
        scope,
        Project(project_id, "夏祭り", tags, 1, at, at),
        [InfoItem("会場", "公園", at, at)],
    )
    projects.create_document(
        scope, projects_target(project_id), Document(f"doc_{project_id}", "説明", "本文", at, at)
    )
    if event_id is not None:
        projects.create_event(
            scope, Event(event_id, project_id, "前夜祭", None, None, event_tags, 1, at, at), []
        )
        projects.put_info(scope, projects_target(project_id, event_id), "出演", "吹奏楽", at)


def projects_target(project_id: str, event_id: str | None = None) -> Any:
    from message_api.domain.models import Target

    return Target(project_id, event_id)


def all_items(table: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {}
    while True:
        response = table.scan(**kwargs)
        items.extend(response["Items"])
        if "LastEvaluatedKey" not in response:
            return items
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
