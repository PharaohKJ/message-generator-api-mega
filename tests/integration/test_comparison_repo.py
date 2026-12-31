"""比較対象の取得と選択の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from message_api.app.comparison import select_comparison_candidates
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Scope
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.job_support import (
    CLIENT,
    OWNER,
    PROJECT_ID,
    SCOPE,
    make_candidate,
    put_candidates,
)

BASE = datetime(2025, 1, 1, tzinfo=UTC)


def put(
    repo: DynamoJobRepository,
    cid: str,
    minutes: int,
    *,
    job_id: str = "job-1",
    event_id: str | None = None,
    project_id: str = PROJECT_ID,
    scope: Scope = SCOPE,
) -> None:
    put_candidates(
        repo,
        [make_candidate(cid, f"本文-{cid}")],
        job_id=job_id,
        project_id=project_id,
        event_id=event_id,
        created_at=BASE + timedelta(minutes=minutes),
        scope=scope,
    )


def ids(result: Any) -> list[str]:
    return [s.candidate.candidate_id for s in result]


def select(repo: DynamoJobRepository, **kwargs: Any) -> Any:
    return select_comparison_candidates(repo, SCOPE, PROJECT_ID, **kwargs)


def test_parent_chain_candidates(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p1")
    put(repo, "b", 2, job_id="p2")
    put(repo, "x", 3, job_id="other", event_id="evt_1")
    assert ids(select(repo, parent_job_ids=["p1", "p2"])) == ["b", "a"]


def test_same_event_candidates_only(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, event_id="evt_1")
    put(repo, "b", 2, event_id="evt_1", job_id="job-2")
    put(repo, "c", 3, event_id="evt_2")
    put(repo, "n", 4)
    assert ids(select(repo, event_id="evt_1")) == ["b", "a"]
    assert ids(select(repo, event_id="evt_2")) == ["c"]


def test_no_event_compares_only_candidates_without_event(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1)
    put(repo, "b", 2, event_id="evt_1")
    put(repo, "c", 3)
    assert ids(select(repo)) == ["c", "a"]


def test_combined_dedup_and_newest_first(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p")
    put(repo, "b", 2, job_id="p", event_id="e")
    put(repo, "c", 3, job_id="q", event_id="e")
    assert ids(select(repo, parent_job_ids=["p"], event_id="e")) == ["c", "b", "a"]


def test_max_50_newest(repo: DynamoJobRepository) -> None:
    for i in range(55):
        put(repo, f"c{i:02d}", i, event_id="e")
    result = select(repo, event_id="e")
    assert ids(result) == [f"c{i:02d}" for i in range(54, 4, -1)]


def test_other_owner_client_and_project_excluded(repo: DynamoJobRepository) -> None:
    put(repo, "mine", 1, job_id="p", event_id="e")
    put(repo, "o2", 2, job_id="p", event_id="e", scope=Scope(CLIENT, "owner-2"))
    put(repo, "c2", 3, job_id="p", event_id="e", scope=Scope("client-b", OWNER))
    put(repo, "p2", 4, job_id="p", event_id="e", project_id="prj_other")
    assert ids(select(repo, parent_job_ids=["p"], event_id="e")) == ["mine"]


def test_hidden_excluded(repo: DynamoJobRepository, projects: DynamoProjectRepository) -> None:
    put(repo, "keep", 1, job_id="p", event_id="e")
    put(repo, "hid", 2, job_id="p", event_id="e")
    projects.mark_candidates_hidden(SCOPE, PROJECT_ID, ["hid"], hidden_at=BASE + timedelta(days=1))
    assert ids(select(repo, parent_job_ids=["p"], event_id="e")) == ["keep"]


def test_proofread_returns_empty(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p", event_id="e")
    result = select(
        repo, parent_job_ids=["p"], event_id="e", generation_mode=GenerationMode.PROOFREAD
    )
    assert result == ()


def test_comparison_lookup_uses_gsi2(repo: DynamoJobRepository, table: Any) -> None:
    put(repo, "a", 1, event_id="e")
    calls: list[str | None] = []
    original = table.query

    def spy(**kwargs: Any) -> Any:
        calls.append(kwargs.get("IndexName"))
        return original(**kwargs)

    table.query = spy
    try:
        found = repo.list_comparison_candidates(SCOPE, PROJECT_ID, "e", limit=50)
    finally:
        table.query = original
    assert [s.candidate.candidate_id for s in found] == ["a"]
    assert calls == [keys.GSI2_NAME]
