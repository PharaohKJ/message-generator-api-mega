"""比較対象の取得と選択の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from message_api.app.comparison import select_comparison_candidates
from message_api.domain.enums import GenerationMode
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.test_job_repository import CLIENT, OWNER, make_candidate

BASE = datetime(2025, 1, 1, tzinfo=UTC)


def put(
    repo: DynamoJobRepository,
    cid: str,
    minutes: int,
    *,
    job_id: str = "job-1",
    event_ref: str | None = None,
    client_id: str = CLIENT,
    owner_id: str = OWNER,
) -> None:
    repo.put_candidates(
        client_id,
        owner_id,
        job_id,
        [make_candidate(cid, f"本文-{cid}")],
        event_ref=event_ref,
        platform="x",
        created_at=BASE + timedelta(minutes=minutes),
        ttl_days=30,
    )


def ids(result: Any) -> list[str]:
    return [s.candidate.candidate_id for s in result]


def select(repo: DynamoJobRepository, **kwargs: Any) -> Any:
    return select_comparison_candidates(repo, client_id=CLIENT, owner_id=OWNER, **kwargs)


def test_parent_chain_candidates(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p1")
    put(repo, "b", 2, job_id="p2")
    put(repo, "x", 3, job_id="other")
    assert ids(select(repo, parent_job_ids=["p1", "p2"])) == ["b", "a"]


def test_same_event_ref_candidates(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, event_ref="e1")
    put(repo, "b", 2, event_ref="e1", job_id="job-2")
    put(repo, "c", 3, event_ref="e2")
    assert ids(select(repo, event_ref="e1")) == ["b", "a"]


def test_combined_dedup_and_newest_first(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p")
    put(repo, "b", 2, job_id="p", event_ref="e")
    put(repo, "c", 3, job_id="q", event_ref="e")
    assert ids(select(repo, parent_job_ids=["p"], event_ref="e")) == ["c", "b", "a"]


def test_max_20_newest(repo: DynamoJobRepository) -> None:
    for i in range(25):
        put(repo, f"c{i:02d}", i, event_ref="e")
    result = select(repo, event_ref="e")
    assert ids(result) == [f"c{i:02d}" for i in range(24, 4, -1)]


def test_other_owner_and_client_excluded(repo: DynamoJobRepository) -> None:
    put(repo, "mine", 1, job_id="p", event_ref="e")
    put(repo, "o2", 2, job_id="p", event_ref="e", owner_id="owner-2")
    put(repo, "c2", 3, job_id="p", event_ref="e", client_id="client-b")
    assert ids(select(repo, parent_job_ids=["p"], event_ref="e")) == ["mine"]


def test_deleted_and_hidden_excluded(repo: DynamoJobRepository) -> None:
    put(repo, "keep", 1, job_id="p", event_ref="e")
    put(repo, "hid", 2, job_id="p", event_ref="e")
    put(repo, "del", 3, job_id="p", event_ref="e")
    repo.mark_candidates_hidden(CLIENT, OWNER, ["hid"], hidden_at=BASE + timedelta(days=1))
    repo.mark_owner_deleted(
        CLIENT, OWNER, deleted_at=BASE + timedelta(days=1), as_of=BASE + timedelta(minutes=1)
    )
    # keep（1 分）は削除の受付時点までに作られたので削除済み、hid も除外、del は残る
    assert ids(select(repo, parent_job_ids=["p"], event_ref="e")) == ["del"]


def test_empty_without_event_ref_and_parent(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, event_ref="e")
    assert select(repo) == ()


def test_proofread_returns_empty(repo: DynamoJobRepository) -> None:
    put(repo, "a", 1, job_id="p", event_ref="e")
    result = select(
        repo, parent_job_ids=["p"], event_ref="e", generation_mode=GenerationMode.PROOFREAD
    )
    assert result == ()


def test_event_ref_lookup_uses_gsi2(repo: DynamoJobRepository, table: Any) -> None:
    put(repo, "a", 1, event_ref="e")
    calls: list[str | None] = []
    original = table.query

    def spy(**kwargs: Any) -> Any:
        calls.append(kwargs.get("IndexName"))
        return original(**kwargs)

    table.query = spy
    try:
        found = repo.list_candidates_by_event_ref(CLIENT, OWNER, "e", limit=20)
    finally:
        table.query = original
    assert [s.candidate.candidate_id for s in found] == ["a"]
    assert calls == [keys.GSI2_NAME]
