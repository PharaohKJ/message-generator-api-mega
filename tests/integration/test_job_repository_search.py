"""生成履歴の検索（DynamoJobRepository.search_candidates）の結合テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from message_api.app.ports import CandidateRecord, InvalidCursorError, Page
from message_api.domain.models import Scope
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.job_support import (
    CLIENT,
    OWNER,
    PROJECT_ID,
    SCOPE,
    make_candidate,
    make_job,
    put_candidates,
)

BASE = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)


def add(
    repo: DynamoJobRepository,
    candidate_id: str,
    *,
    at: datetime = BASE,
    body: str = "本文",
    platform: str = "x",
    event_id: str | None = None,
    scope: Scope = SCOPE,
    project_id: str = PROJECT_ID,
    job_id: str = "job-1",
) -> None:
    put_candidates(
        repo,
        [make_candidate(candidate_id, body)],
        job_id=job_id,
        project_id=project_id,
        event_id=event_id,
        platform=platform,
        created_at=at,
        scope=scope,
    )


def ids(page: Page[CandidateRecord]) -> list[str]:
    return [r.candidate_id for r in page.items]


def search(repo: DynamoJobRepository, **kwargs: Any) -> Page[CandidateRecord]:
    return repo.search_candidates(SCOPE, PROJECT_ID, **kwargs)


def test_empty_result(repo: DynamoJobRepository) -> None:
    page = search(repo)
    assert page.items == ()
    assert page.next_cursor is None


def test_newest_first_and_stable_for_same_time(repo: DynamoJobRepository) -> None:
    add(repo, "c-old", at=BASE)
    add(repo, "c-b", at=BASE + timedelta(hours=1))
    add(repo, "c-a", at=BASE + timedelta(hours=1))
    add(repo, "c-new", at=BASE + timedelta(hours=2))
    first = ids(search(repo))
    assert first == ["c-new", "c-b", "c-a", "c-old"]
    assert ids(search(repo)) == first


def test_only_own_client_owner_and_project(repo: DynamoJobRepository) -> None:
    add(repo, "mine")
    add(repo, "other-owner", scope=Scope(CLIENT, "owner-2"))
    add(repo, "other-client", scope=Scope("client-b", OWNER))
    add(repo, "other-project", project_id="prj_other")
    assert ids(search(repo)) == ["mine"]


def test_soft_deleted_excluded(
    repo: DynamoJobRepository, projects: DynamoProjectRepository
) -> None:
    add(repo, "keep")
    add(repo, "gone", at=BASE + timedelta(minutes=1))
    marked = projects.mark_candidates_hidden(
        SCOPE, PROJECT_ID, ["gone"], hidden_at=BASE + timedelta(days=1)
    )
    assert marked == 1
    assert ids(search(repo)) == ["keep"]


def test_filters_and_and_combination(repo: DynamoJobRepository) -> None:
    add(repo, "a", at=BASE, platform="x", event_id="evt_1", body="夏祭りのお知らせ")
    add(repo, "b", at=BASE + timedelta(days=1), platform="x", event_id="evt_2", body="夏祭り")
    add(repo, "c", at=BASE + timedelta(days=2), platform="instagram", event_id="evt_1")
    add(repo, "d", at=BASE + timedelta(days=3), platform="x", body="冬の話")

    def found(**kw: Any) -> list[str]:
        return ids(search(repo, **kw))

    assert found(platform="x") == ["d", "b", "a"]
    assert found(event_id="evt_1") == ["c", "a"]
    assert found(keyword="夏祭り") == ["b", "a"]
    assert found(keyword="夏祭") == ["b", "a"]
    assert found(platform="x", event_id="evt_1", keyword="夏") == ["a"]
    assert found(platform="x", event_id="evt_1", keyword="冬") == []


def test_created_range_is_inclusive_and_open_ended(repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(repo, f"c{i}", at=BASE + timedelta(days=i))
    start, end = BASE + timedelta(days=1), BASE + timedelta(days=2)
    assert ids(search(repo, created_from=start, created_to=end)) == ["c2", "c1"]
    assert ids(search(repo, created_from=end)) == ["c3", "c2"]
    assert ids(search(repo, created_to=start)) == ["c1", "c0"]


def test_record_fields(repo: DynamoJobRepository) -> None:
    repo.put_job(SCOPE, make_job(), ttl_days=30)
    add(repo, "c1", event_id="evt_1", body="こんにちは")
    add(repo, "c2", at=BASE + timedelta(minutes=1))
    by_id = {r.candidate_id: r for r in search(repo).items}
    record = by_id["c1"]
    assert record.job_id == "job-1"
    assert record.project_id == PROJECT_ID
    assert record.body == "こんにちは"
    assert record.generation_mode is not None and record.generation_mode.value == "generate"
    assert record.platform == "x"
    assert record.event_id == "evt_1"
    assert record.created_at == BASE
    assert by_id["c2"].event_id is None


def test_history_remains_after_event_is_gone(repo: DynamoJobRepository) -> None:
    # Candidate は event_id を持つだけで、Event の存在に依存しない
    add(repo, "c1", event_id="evt_gone")
    assert ids(search(repo, event_id="evt_gone")) == ["c1"]


def test_paging_covers_all_without_duplicates(repo: DynamoJobRepository) -> None:
    for i in range(7):
        add(repo, f"c{i}", at=BASE + timedelta(seconds=i // 2))
    expected = ids(search(repo, limit=100))
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = search(repo, limit=3, cursor=cursor)
        seen.extend(ids(page))
        pages += 1
        if page.next_cursor is None:
            assert len(page.items) <= 3
            break
        assert len(page.items) == 3
        cursor = page.next_cursor
    assert pages == 3
    assert seen == expected
    assert len(set(seen)) == 7


def test_exact_multiple_has_no_trailing_cursor(repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(repo, f"c{i}", at=BASE + timedelta(seconds=i))
    first = search(repo, limit=2)
    assert first.next_cursor is not None
    last = search(repo, limit=2, cursor=first.next_cursor)
    assert len(last.items) == 2
    assert last.next_cursor is None


def test_filter_sparse_pages_still_fill_limit(repo: DynamoJobRepository) -> None:
    # 一致するものが 100 件の読み取り上限をまたいで散らばっていても limit 件まで読み進める
    for i in range(250):
        add(repo, f"c{i:03d}", at=BASE + timedelta(seconds=i), body="hit" if i % 100 == 0 else "x")
    page = search(repo, keyword="hit", limit=2)
    assert ids(page) == ["c200", "c100"]
    assert page.next_cursor is not None
    rest = search(repo, keyword="hit", limit=2, cursor=page.next_cursor)
    assert ids(rest) == ["c000"]
    assert rest.next_cursor is None


def test_cursor_rejections(repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(repo, f"c{i}", at=BASE + timedelta(seconds=i))
    cursor = search(repo, limit=2, platform="x").next_cursor
    assert cursor is not None
    kwargs: dict[str, Any] = {"limit": 2, "platform": "x"}
    body, signature = cursor.split(".")
    tampered = [
        body + "A." + signature,
        body + "." + signature[:-2] + ("AA" if signature[-2:] != "AA" else "BB"),
        "garbage",
        "",
        "a.b.c",
        "!!!.???",
    ]
    for bad in tampered:
        with pytest.raises(InvalidCursorError):
            search(repo, cursor=bad, **kwargs)
    # 別の鍵で署名されたもの
    other = DynamoJobRepository(repo._table, cursor_secret=b"other")
    with pytest.raises(InvalidCursorError):
        other.search_candidates(SCOPE, PROJECT_ID, cursor=cursor, **kwargs)
    # 別の API_Client、別の Owner、別の Project、別の検索条件
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(Scope("client-b", OWNER), PROJECT_ID, cursor=cursor, **kwargs)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(Scope(CLIENT, "owner-2"), PROJECT_ID, cursor=cursor, **kwargs)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(SCOPE, "prj_other", cursor=cursor, **kwargs)
    with pytest.raises(InvalidCursorError):
        search(repo, cursor=cursor, limit=2, platform="instagram")
    with pytest.raises(InvalidCursorError):
        search(repo, cursor=cursor, limit=2)
    # 正しい条件なら通る
    assert search(repo, cursor=cursor, **kwargs).items


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 101},
        {"keyword": ""},
        {"keyword": "a" * 201},
        {"created_from": BASE, "created_to": BASE - timedelta(seconds=1)},
        {"created_from": datetime(2025, 1, 1)},
    ],
)
def test_validation_errors(repo: DynamoJobRepository, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        search(repo, **kwargs)
