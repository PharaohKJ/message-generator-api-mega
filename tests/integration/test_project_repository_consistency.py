"""DynamoProjectRepository の読み取りが強い整合性であることの結合テスト。

moto は結果整合の読み取りでも常に最新の値を返すので、古い値が返る場合は再現できない。そこで、
moto のテーブルとクライアントを包み、Query と BatchGetItem に ``ConsistentRead=True`` が
渡ることを確かめる（design「操作ごとの DynamoDB の処理」、要件 6.4、6.5、7.1、7.4、8.4）。
"""

from __future__ import annotations

from typing import Any

import pytest

from message_api.domain.models import Target
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.project_support import SCOPE, SECRET, Factory, info


class RecordingTable:
    """``query`` の引数を記録するテーブル。処理は moto のテーブルに任せる。"""

    def __init__(self, real: Any) -> None:
        self._real = real
        self.queries: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> Any:
        self.queries.append(kwargs)
        return self._real.query(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class RecordingClient:
    """``batch_get_item`` の引数を記録するクライアント。処理は moto のクライアントに任せる。"""

    def __init__(self, real: Any) -> None:
        self._real = real
        self.batch_gets: list[dict[str, Any]] = []

    def batch_get_item(self, **kwargs: Any) -> Any:
        self.batch_gets.append(kwargs["RequestItems"])
        return self._real.batch_get_item(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


@pytest.fixture
def f() -> Factory:
    return Factory()


@pytest.fixture
def recorded(table: Any) -> tuple[DynamoProjectRepository, RecordingTable, RecordingClient]:
    pr = DynamoProjectRepository(table, cursor_secret=SECRET)
    recording_table = RecordingTable(pr._table)
    recording_client = RecordingClient(pr._client)
    pr._table = recording_table
    pr._client = recording_client
    return pr, recording_table, recording_client


def test_query_と_batch_get_item_はすべて強い整合性で読む(
    recorded: tuple[DynamoProjectRepository, RecordingTable, RecordingClient], f: Factory
) -> None:
    pr, recording_table, recording_client = recorded
    project = f.project(tags=("夏", "音楽"))
    pr.create_project(SCOPE, project, [info("会場")])
    pid = project.project_id
    event = f.event(pid, tags=("夏",))
    assert pr.create_event(SCOPE, event, [info("出演")])
    eid = event.event_id

    # 件数を数える Query（Info の新規の登録、Document の作成）
    assert pr.put_info(SCOPE, Target(pid), "参加費", "無料", f.now()) is not None
    assert pr.put_info(SCOPE, Target(pid, eid), "集合", "駅前", f.now()) is not None
    assert pr.create_document(SCOPE, Target(pid), f.document())
    assert pr.create_document(SCOPE, Target(pid, eid), f.document())
    # 一覧と Tag 検索（_page と、Tag 検索の BatchGetItem）
    assert len(pr.list_projects(SCOPE, (), 10, None).items) == 1
    assert len(pr.list_projects(SCOPE, ("夏", "音楽"), 10, None).items) == 1
    page = pr.list_events(SCOPE, pid, (), 10, None)
    assert page is not None and len(page.items) == 1
    page = pr.list_events(SCOPE, pid, ("夏",), 10, None)
    assert page is not None and len(page.items) == 1
    assert len(pr.search_events(SCOPE, ("夏",), 10, None).items) == 1
    # Info と Document の一覧、生成の背景資料（_query_all）
    assert [i.key for i in pr.list_info(SCOPE, Target(pid)) or []] == ["会場", "参加費"]
    assert len(pr.list_documents(SCOPE, Target(pid, eid)) or []) == 1
    sources = pr.load_context_sources(SCOPE, pid, eid)
    assert sources is not None
    assert [i.key for i in sources.project_info] == ["会場", "参加費"]
    assert [i.key for i in sources.event_info] == ["出演", "集合"]
    # Owner の削除の対象集め
    assert pr.mark_owner_deleted(SCOPE, f.now()) == 1

    assert len(recording_table.queries) >= 10
    assert [q for q in recording_table.queries if q.get("ConsistentRead") is not True] == []
    assert len(recording_client.batch_gets) >= 3
    for request in recording_client.batch_gets:
        assert all(spec.get("ConsistentRead") is True for spec in request.values()), request
