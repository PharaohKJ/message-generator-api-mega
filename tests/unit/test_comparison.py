"""比較対象の Candidate の選択の単体テスト（リポジトリのフェイクを使う）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from message_api.app.comparison import (
    comparison_bodies,
    comparison_candidate_ids,
    select_comparison_candidates,
)
from message_api.app.ports import StoredCandidate
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Candidate

BASE = datetime(2025, 1, 1, tzinfo=UTC)


def stored(
    cid: str,
    minutes: int,
    *,
    job_id: str = "job-1",
    event_ref: str | None = None,
    client_id: str = "c",
    owner_id: str = "o",
) -> StoredCandidate:
    return StoredCandidate(
        candidate=Candidate(candidate_id=cid, body=f"本文-{cid}", hashtags=(), length=3),
        client_id=client_id,
        owner_id=owner_id,
        job_id=job_id,
        platform="x",
        created_at=BASE + timedelta(minutes=minutes),
        event_ref=event_ref,
    )


class FakeRepo:
    """比較対象の取得だけを持つフェイク。呼び出しを記録する。"""

    def __init__(self, items: Sequence[StoredCandidate]) -> None:
        self.items = list(items)
        self.calls: list[str] = []

    def list_candidates_by_event_ref(
        self, client_id: str, owner_id: str, event_ref: str, *, limit: int
    ) -> list[StoredCandidate]:
        self.calls.append("event")
        hits = [s for s in self.items if s.event_ref == event_ref]
        return sorted(hits, key=lambda s: s.created_at, reverse=True)[:limit]

    def list_candidates_for_jobs(
        self, client_id: str, owner_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        self.calls.append("jobs")
        hits = [s for s in self.items if s.job_id in job_ids]
        return sorted(hits, key=lambda s: s.created_at, reverse=True)[:limit]


def select(repo: FakeRepo, **kwargs: object) -> tuple[StoredCandidate, ...]:
    return select_comparison_candidates(repo, client_id="c", owner_id="o", **kwargs)  # type: ignore[arg-type]


def test_no_parent_and_no_event_ref_is_empty() -> None:
    repo = FakeRepo([stored("a", 1)])
    assert select(repo) == ()
    assert repo.calls == []


def test_combines_parents_and_event_ref_without_duplicates_newest_first() -> None:
    repo = FakeRepo(
        [
            stored("a", 1, job_id="p"),
            stored("b", 2, job_id="p", event_ref="e"),
            stored("c", 3, job_id="q", event_ref="e"),
        ]
    )
    result = select(repo, parent_job_ids=["p"], event_ref="e")
    assert [s.candidate.candidate_id for s in result] == ["c", "b", "a"]


def test_limit_applies_after_merge() -> None:
    repo = FakeRepo([stored(f"c{i:02d}", i, job_id="p") for i in range(30)])
    result = select(repo, parent_job_ids=["p"])
    assert len(result) == 20
    assert result[0].candidate.candidate_id == "c29"


def test_proofread_returns_empty() -> None:
    repo = FakeRepo([stored("a", 1, job_id="p")])
    assert select(repo, parent_job_ids=["p"], generation_mode=GenerationMode.PROOFREAD) == ()
    assert repo.calls == []


def test_other_owner_is_dropped_even_if_repo_returns_it() -> None:
    repo = FakeRepo([stored("a", 1, job_id="p", owner_id="other")])
    assert select(repo, parent_job_ids=["p"]) == ()


def test_ids_and_bodies_helpers() -> None:
    repo = FakeRepo([stored("a", 1, job_id="p"), stored("b", 2, job_id="p")])
    kwargs = {"client_id": "c", "owner_id": "o", "parent_job_ids": ["p"]}
    assert comparison_candidate_ids(repo, **kwargs) == ("b", "a")  # type: ignore[arg-type]
    assert comparison_bodies(repo, **kwargs) == ("本文-b", "本文-a")  # type: ignore[arg-type]
