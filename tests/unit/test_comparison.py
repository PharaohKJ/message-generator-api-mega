"""比較対象の Candidate の選択の単体テスト（リポジトリのフェイクを使う）。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from message_api.app.comparison import select_comparison_candidates
from message_api.app.ports import StoredCandidate
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Candidate, Scope

BASE = datetime(2025, 1, 1, tzinfo=UTC)
SCOPE = Scope("c", "o")


def stored(
    cid: str,
    minutes: int,
    *,
    job_id: str = "job-1",
    event_id: str | None = None,
    owner_id: str = "o",
    project_id: str = "p1",
) -> StoredCandidate:
    return StoredCandidate(
        candidate=Candidate(candidate_id=cid, body=f"本文-{cid}", hashtags=(), length=3),
        client_id="c",
        owner_id=owner_id,
        project_id=project_id,
        job_id=job_id,
        platform="x",
        generation_mode=GenerationMode.GENERATE,
        created_at=BASE + timedelta(minutes=minutes),
        event_id=event_id,
    )


class FakeRepo:
    """比較対象の取得だけを持つフェイク。呼び出しを記録する。"""

    def __init__(self, items: Sequence[StoredCandidate]) -> None:
        self.items = list(items)
        self.calls: list[str] = []

    def list_comparison_candidates(
        self, scope: Scope, project_id: str, event_id: str | None, *, limit: int
    ) -> list[StoredCandidate]:
        self.calls.append("comparison")
        hits = [s for s in self.items if s.event_id == event_id and s.project_id == project_id]
        return sorted(hits, key=lambda s: s.created_at, reverse=True)[:limit]

    def list_candidates_for_jobs(
        self, scope: Scope, project_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        self.calls.append("jobs")
        hits = [s for s in self.items if s.job_id in job_ids]
        return sorted(hits, key=lambda s: s.created_at, reverse=True)[:limit]


def select(repo: FakeRepo, **kwargs: object) -> tuple[StoredCandidate, ...]:
    return select_comparison_candidates(repo, SCOPE, "p1", **kwargs)  # type: ignore[arg-type]


def ids(result: Sequence[StoredCandidate]) -> list[str]:
    return [s.candidate.candidate_id for s in result]


def test_without_event_compares_only_candidates_without_event() -> None:
    repo = FakeRepo([stored("a", 1), stored("b", 2, event_id="e")])
    assert ids(select(repo)) == ["a"]
    assert repo.calls == ["comparison"]


def test_with_event_compares_only_that_event() -> None:
    repo = FakeRepo([stored("a", 1), stored("b", 2, event_id="e"), stored("c", 3, event_id="f")])
    assert ids(select(repo, event_id="e")) == ["b"]


def test_combines_parents_and_event_without_duplicates_newest_first() -> None:
    repo = FakeRepo(
        [
            stored("a", 1, job_id="p"),
            stored("b", 2, job_id="p", event_id="e"),
            stored("c", 3, job_id="q", event_id="e"),
        ]
    )
    result = select(repo, parent_job_ids=["p"], event_id="e")
    assert ids(result) == ["c", "b", "a"]


def test_limit_applies_after_merge() -> None:
    repo = FakeRepo([stored(f"c{i:02d}", i, job_id="p") for i in range(60)])
    result = select(repo, parent_job_ids=["p"])
    assert len(result) == 50
    assert result[0].candidate.candidate_id == "c59"


def test_proofread_returns_empty() -> None:
    repo = FakeRepo([stored("a", 1, job_id="p")])
    assert select(repo, parent_job_ids=["p"], generation_mode=GenerationMode.PROOFREAD) == ()
    assert repo.calls == []


def test_other_owner_and_project_are_dropped_even_if_repo_returns_them() -> None:
    repo = FakeRepo(
        [
            stored("a", 1, job_id="p", owner_id="other"),
            stored("b", 2, job_id="p", project_id="other"),
        ]
    )
    assert select(repo, parent_job_ids=["p"]) == ()
