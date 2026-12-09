"""Message_History の検索（DynamoJobRepository.search_candidates）の結合テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from message_api.app.ports import CandidatePage, InvalidCursorError
from message_api.domain.enums import GenerationMode
from message_api.domain.models import EventInfo, GenerationJob, JobInput
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.test_job_repository import (
    CLIENT,
    OWNER,
    make_candidate,
    make_job,
)

SECRET = b"test-cursor-secret"
BASE = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def search_repo(table: Any) -> DynamoJobRepository:
    return DynamoJobRepository(table, cursor_secret=SECRET)


def add(
    repo: DynamoJobRepository,
    candidate_id: str,
    *,
    at: datetime = BASE,
    body: str = "本文",
    platform: str = "x",
    event_ref: str | None = None,
    owner: str = OWNER,
    client: str = CLIENT,
    job_id: str = "job-1",
) -> None:
    repo.put_candidates(
        client,
        owner,
        job_id,
        [make_candidate(candidate_id, body)],
        event_ref=event_ref,
        platform=platform,
        created_at=at,
        ttl_days=30,
    )


def ids(page: CandidatePage) -> list[str]:
    return [r.candidate_id for r in page.items]


def test_empty_result(search_repo: DynamoJobRepository) -> None:
    page = search_repo.search_candidates(CLIENT, OWNER)
    assert page.items == ()
    assert page.next_cursor is None


def test_newest_first_and_stable_for_same_time(search_repo: DynamoJobRepository) -> None:
    add(search_repo, "c-old", at=BASE)
    add(search_repo, "c-b", at=BASE + timedelta(hours=1))
    add(search_repo, "c-a", at=BASE + timedelta(hours=1))
    add(search_repo, "c-new", at=BASE + timedelta(hours=2))
    first = ids(search_repo.search_candidates(CLIENT, OWNER))
    assert first == ["c-new", "c-b", "c-a", "c-old"]
    assert ids(search_repo.search_candidates(CLIENT, OWNER)) == first


def test_only_own_client_and_owner(search_repo: DynamoJobRepository) -> None:
    add(search_repo, "mine")
    add(search_repo, "other-owner", owner="owner-2")
    add(search_repo, "other-client", client="client-b")
    assert ids(search_repo.search_candidates(CLIENT, OWNER)) == ["mine"]


def test_soft_deleted_excluded(search_repo: DynamoJobRepository) -> None:
    add(search_repo, "keep")
    add(search_repo, "gone", at=BASE + timedelta(minutes=1))
    search_repo.mark_candidates_hidden(CLIENT, OWNER, ["gone"], hidden_at=BASE + timedelta(days=1))
    assert ids(search_repo.search_candidates(CLIENT, OWNER)) == ["keep"]


def test_filters_and_and_combination(search_repo: DynamoJobRepository) -> None:
    add(search_repo, "a", at=BASE, platform="x", event_ref="ev-1", body="夏祭りのお知らせ")
    add(
        search_repo, "b", at=BASE + timedelta(days=1), platform="x", event_ref="ev-2", body="夏祭り"
    )
    add(search_repo, "c", at=BASE + timedelta(days=2), platform="instagram", event_ref="ev-1")
    add(search_repo, "d", at=BASE + timedelta(days=3), platform="x", body="冬の話")

    def search(**kw: Any) -> list[str]:
        return ids(search_repo.search_candidates(CLIENT, OWNER, **kw))

    assert search(platform="x") == ["d", "b", "a"]
    assert search(event_ref="ev-1") == ["c", "a"]
    assert search(keyword="夏祭り") == ["b", "a"]
    assert search(keyword="夏祭") == ["b", "a"]
    assert search(platform="x", event_ref="ev-1", keyword="夏") == ["a"]
    assert search(platform="x", event_ref="ev-1", keyword="冬") == []


def test_created_range_is_inclusive_and_open_ended(search_repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(search_repo, f"c{i}", at=BASE + timedelta(days=i))
    start, end = BASE + timedelta(days=1), BASE + timedelta(days=2)
    both = search_repo.search_candidates(CLIENT, OWNER, created_from=start, created_to=end)
    assert ids(both) == ["c2", "c1"]
    assert ids(search_repo.search_candidates(CLIENT, OWNER, created_from=end)) == ["c3", "c2"]
    assert ids(search_repo.search_candidates(CLIENT, OWNER, created_to=start)) == ["c1", "c0"]


def test_record_fields_with_job_lookup(search_repo: DynamoJobRepository) -> None:
    job = make_job()
    job = GenerationJob(
        **{
            **job.__dict__,
            "generation_mode": GenerationMode.FROM_BULLETS,
            "input": JobInput(event_info=EventInfo(event_ref="ev-1", event_name="夏祭り")),
        }
    )
    search_repo.put_job(CLIENT, OWNER, job, ttl_days=30)
    add(search_repo, "c1", event_ref="ev-1", body="こんにちは")
    add(search_repo, "c2", at=BASE + timedelta(minutes=1), job_id="no-such-job")
    page = search_repo.search_candidates(CLIENT, OWNER)
    by_id = {r.candidate_id: r for r in page.items}
    record = by_id["c1"]
    assert record.job_id == "job-1"
    assert record.body == "こんにちは"
    assert record.generation_mode == GenerationMode.FROM_BULLETS
    assert record.platform == "x"
    assert record.event_name == "夏祭り"
    assert record.event_ref == "ev-1"
    assert record.created_at == BASE
    assert record.created_at.utcoffset() is not None
    assert by_id["c2"].event_ref is None
    assert by_id["c2"].event_name is None


def test_paging_covers_all_without_duplicates(search_repo: DynamoJobRepository) -> None:
    for i in range(7):
        add(search_repo, f"c{i}", at=BASE + timedelta(seconds=i // 2))
    expected = ids(search_repo.search_candidates(CLIENT, OWNER, limit=100))
    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        page = search_repo.search_candidates(CLIENT, OWNER, limit=3, cursor=cursor)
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


def test_exact_multiple_has_no_trailing_cursor(search_repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(search_repo, f"c{i}", at=BASE + timedelta(seconds=i))
    first = search_repo.search_candidates(CLIENT, OWNER, limit=2)
    assert first.next_cursor is not None
    last = search_repo.search_candidates(CLIENT, OWNER, limit=2, cursor=first.next_cursor)
    assert len(last.items) == 2
    assert last.next_cursor is None


def test_filter_sparse_pages_still_fill_limit(search_repo: DynamoJobRepository) -> None:
    # 一致するものが 100 件の読み取り上限をまたいで散らばっていても limit 件まで読み進める
    for i in range(250):
        add(
            search_repo,
            f"c{i:03d}",
            at=BASE + timedelta(seconds=i),
            body="hit" if i % 100 == 0 else "x",
        )
    page = search_repo.search_candidates(CLIENT, OWNER, keyword="hit", limit=2)
    assert ids(page) == ["c200", "c100"]
    assert page.next_cursor is not None
    rest = search_repo.search_candidates(
        CLIENT, OWNER, keyword="hit", limit=2, cursor=page.next_cursor
    )
    assert ids(rest) == ["c000"]
    assert rest.next_cursor is None


def test_cursor_rejections(search_repo: DynamoJobRepository) -> None:
    for i in range(4):
        add(search_repo, f"c{i}", at=BASE + timedelta(seconds=i))
    cursor = search_repo.search_candidates(CLIENT, OWNER, limit=2, platform="x").next_cursor
    assert cursor is not None
    kwargs: dict[str, Any] = {"limit": 2, "platform": "x"}
    # 改ざん・形式不正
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
            search_repo.search_candidates(CLIENT, OWNER, cursor=bad, **kwargs)
    # 別の鍵で署名されたもの
    other = DynamoJobRepository(search_repo._table, cursor_secret=b"other")
    with pytest.raises(InvalidCursorError):
        other.search_candidates(CLIENT, OWNER, cursor=cursor, **kwargs)
    # 別の API_Client、別の Owner、別の検索条件
    with pytest.raises(InvalidCursorError):
        search_repo.search_candidates("client-b", OWNER, cursor=cursor, **kwargs)
    with pytest.raises(InvalidCursorError):
        search_repo.search_candidates(CLIENT, "owner-2", cursor=cursor, **kwargs)
    with pytest.raises(InvalidCursorError):
        search_repo.search_candidates(CLIENT, OWNER, cursor=cursor, limit=2, platform="instagram")
    with pytest.raises(InvalidCursorError):
        search_repo.search_candidates(CLIENT, OWNER, cursor=cursor, limit=2)
    # 正しい条件なら通る
    assert search_repo.search_candidates(CLIENT, OWNER, cursor=cursor, **kwargs).items


@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": 101},
        {"keyword": ""},
        {"keyword": "a" * 101},
        {"created_from": BASE, "created_to": BASE - timedelta(seconds=1)},
        {"created_from": datetime(2025, 1, 1)},
    ],
)
def test_validation_errors(search_repo: DynamoJobRepository, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        search_repo.search_candidates(CLIENT, OWNER, **kwargs)


def test_empty_owner_id_is_rejected(search_repo: DynamoJobRepository) -> None:
    with pytest.raises(ValueError):
        search_repo.search_candidates(CLIENT, "")
