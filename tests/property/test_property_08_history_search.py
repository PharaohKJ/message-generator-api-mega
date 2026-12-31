"""Property 8: 生成履歴の検索は並び・フィルタ・被覆を満たす

**Validates: Requirements 8.5, 8.8, 8.10**

DynamoJobRepository.search_candidates を moto の DynamoDB に対して検証する。
参照モデルは単純な Python のフィルタと並べ替えで、実装の結果と一致することを確かめる。
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.app.ports import CandidateRecord, InvalidCursorError, Page
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Scope
from message_api.infra.job_repository import DynamoJobRepository
from tests.integration.job_support import make_candidate

TABLE_NAME = "message-api-property-08"
SECRET = b"property-08-secret"
BASE = datetime(2025, 3, 1, 12, 0, 0, tzinfo=UTC)
KEYWORD = "夏祭"
PLATFORMS = ("x", "instagram", "facebook")
EVENT_IDS = ("evt_1", "evt_2")
BODIES = ("夏祭りのお知らせ", "冬の話", "夏祭", "本文だけ", "祭夏")

# 方式: moto のテーブルはモジュール単位で 1 つだけ作る。例ごとに一意な client_id / owner_id を
# 使うので、例どうしのデータは混ざらない。DynamoDB 呼び出しが遅いので、このファイルだけ
# max_examples=50 に下げる（プロファイル既定の 200 例は使わない）。
PBT_SETTINGS = settings(max_examples=50, deadline=None)

_counter = itertools.count()


@pytest.fixture(scope="module")
def repo() -> Iterator[DynamoJobRepository]:
    """cdk の data_stack と同じキーと GSI を持つテーブルを作る（モジュール単位）。"""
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
        yield DynamoJobRepository(resource.Table(TABLE_NAME), cursor_secret=SECRET)


@dataclass(frozen=True)
class Item:
    """参照モデル側の Candidate。"""

    candidate_id: str
    offset_ms: int
    platform: str
    event_id: str | None
    body: str

    @property
    def created_at(self) -> datetime:
        return BASE + timedelta(milliseconds=self.offset_ms)


@dataclass(frozen=True)
class Query:
    """検索条件。None は省略。"""

    platform: str | None
    event_id: str | None
    from_ms: int | None
    to_ms: int | None
    keyword: str | None

    def kwargs(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "event_id": self.event_id,
            "created_from": None if self.from_ms is None else _at(self.from_ms),
            "created_to": None if self.to_ms is None else _at(self.to_ms),
            "keyword": self.keyword,
        }


def _at(offset_ms: int) -> datetime:
    return BASE + timedelta(milliseconds=offset_ms)


# 時刻は 0〜30 ミリ秒に詰めて、同じ日時の Candidate を多く作る
items_strategy = st.lists(
    st.tuples(
        st.integers(0, 30),
        st.sampled_from(PLATFORMS),
        st.sampled_from((None, *EVENT_IDS)),
        st.sampled_from(BODIES),
    ),
    max_size=25,
)


@st.composite
def queries(draw: st.DrawFn) -> Query:
    from_ms = draw(st.none() | st.integers(-5, 35))
    to_ms = draw(st.none() | st.integers(-5, 35))
    if from_ms is not None and to_ms is not None and to_ms < from_ms:
        from_ms, to_ms = to_ms, from_ms
    return Query(
        platform=draw(st.none() | st.sampled_from(PLATFORMS)),
        event_id=draw(st.none() | st.sampled_from(EVENT_IDS)),
        from_ms=from_ms,
        to_ms=to_ms,
        keyword=draw(st.none() | st.sampled_from((KEYWORD, "夏", "冬", "本文", "なし"))),
    )


limits = st.integers(1, 6) | st.integers(1, 100)


PROJECT = "prj_property"


def _store(repo: DynamoJobRepository, raw: list[tuple[Any, ...]]) -> tuple[Scope, list[Item]]:
    """例ごとに一意な client_id / owner_id で Candidate を保存する。"""
    n = next(_counter)
    scope = Scope(f"client-{n}", f"owner-{n}")
    stored: list[Item] = []
    for index, (offset_ms, platform, event_id, body) in enumerate(raw):
        item = Item(f"c{index:03d}", offset_ms, platform, event_id, body)
        repo.put_candidates(
            scope,
            PROJECT,
            f"job-{index}",
            [make_candidate(item.candidate_id, item.body)],
            event_id=item.event_id,
            platform=item.platform,
            generation_mode=GenerationMode.GENERATE,
            created_at=item.created_at,
            ttl_days=30,
        )
        stored.append(item)
    return scope, stored


def _expected(stored: list[Item], query: Query) -> list[str]:
    """参照モデル: 単純なフィルタと、作成日時・ID の降順の並べ替え。"""

    def matches(item: Item) -> bool:
        return (
            (query.platform is None or item.platform == query.platform)
            and (query.event_id is None or item.event_id == query.event_id)
            and (query.from_ms is None or item.offset_ms >= query.from_ms)
            and (query.to_ms is None or item.offset_ms <= query.to_ms)
            and (query.keyword is None or query.keyword in item.body)
        )

    hits = [i for i in stored if matches(i)]
    hits.sort(key=lambda i: (i.offset_ms, i.candidate_id), reverse=True)
    return [i.candidate_id for i in hits]


def _ids(page: Page[CandidateRecord]) -> list[str]:
    return [r.candidate_id for r in page.items]


@PBT_SETTINGS
@given(raw=items_strategy, query=queries(), limit=limits)
def test_search_order_filter_and_coverage(
    repo: DynamoJobRepository, raw: list[tuple[Any, ...]], query: Query, limit: int
) -> None:
    """Property 8: Message_History の検索は並び・フィルタ・被覆を満たす

    **Validates: Requirements 8.5, 8.8, 8.10**

    並び（新しい順、同時刻は同じ順）、フィルタ（参照モデルと一致）、
    被覆（カーソルで全ページをたどると 1 回ずつ現れる）をまとめて確かめる。
    """
    scope, stored = _store(repo, raw)
    expected = _expected(stored, query)
    kwargs = query.kwargs()

    # 並びとフィルタ: 全件取得は参照モデルと一致し、再検索しても同じ順
    full = repo.search_candidates(scope, PROJECT, limit=100, **kwargs)
    assert _ids(full) == expected[:100]
    again = repo.search_candidates(scope, PROJECT, limit=100, **kwargs)
    assert _ids(again) == _ids(full)
    times = [r.created_at for r in full.items]
    assert times == sorted(times, reverse=True)

    # 被覆: カーソルで最後までたどる
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = repo.search_candidates(scope, PROJECT, limit=limit, cursor=cursor, **kwargs)
        assert len(page.items) <= limit
        seen.extend(_ids(page))
        if page.next_cursor is None:
            break
        assert len(page.items) == limit
        cursor = page.next_cursor
    assert seen == expected
    assert len(set(seen)) == len(seen)


@PBT_SETTINGS
@given(
    count=st.integers(2, 8),
    other_platform=st.sampled_from(("instagram", "facebook")),
    flip=st.integers(0, 3),
)
def test_cursor_is_bound_to_conditions_and_signature(
    repo: DynamoJobRepository, count: int, other_platform: str, flip: int
) -> None:
    """Property 8: Message_History の検索は並び・フィルタ・被覆を満たす

    **Validates: Requirements 8.5, 8.8, 8.10**

    別の検索条件・別の Owner・別の API_Client で発行したカーソルと、改ざんしたカーソルは
    InvalidCursorError になる。
    """
    scope, _ = _store(repo, [(i, "x", None, "本文") for i in range(count)])
    page = repo.search_candidates(scope, PROJECT, platform="x", limit=1)
    cursor = page.next_cursor
    assert cursor is not None
    other_owner = Scope(scope.client_id, scope.owner_id + "-x")
    other_client = Scope(scope.client_id + "-x", scope.owner_id)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(scope, PROJECT, platform=other_platform, limit=1, cursor=cursor)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(scope, PROJECT, limit=1, cursor=cursor)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(other_owner, PROJECT, platform="x", limit=1, cursor=cursor)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(other_client, PROJECT, platform="x", limit=1, cursor=cursor)
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(scope, "prj_other", platform="x", limit=1, cursor=cursor)
    # 改ざん: 本体か署名の 1 文字を別の文字に置き換える
    body, signature = cursor.split(".")
    target = body if flip % 2 == 0 else signature
    position = (flip * 7) % max(len(target) - 2, 1)
    replacement = "A" if target[position] != "A" else "B"
    changed = target[:position] + replacement + target[position + 1 :]
    tampered = f"{changed}.{signature}" if target is body else f"{body}.{changed}"
    with pytest.raises(InvalidCursorError):
        repo.search_candidates(scope, PROJECT, platform="x", limit=1, cursor=tampered)

    # 正しい条件なら受理される
    assert repo.search_candidates(scope, PROJECT, platform="x", limit=1, cursor=cursor).items
