"""DynamoProjectRepository の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from message_api.app.ports import (
    ConcurrentUpdateError,
    InvalidCursorError,
    LimitExceededError,
    Page,
)
from message_api.domain.models import Document, Scope, Target
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.project_support import SCOPE, SECRET, Factory, info

OTHER_OWNER = Scope("client-a", "owner-2")
OTHER_CLIENT = Scope("client-b", "owner-1")
JST = timezone(timedelta(hours=9))


@pytest.fixture
def pr(table: Any) -> DynamoProjectRepository:
    return DynamoProjectRepository(table, cursor_secret=SECRET)


@pytest.fixture
def f() -> Factory:
    return Factory()


def make_project(pr: DynamoProjectRepository, f: Factory, **kwargs: Any) -> Any:
    project = f.project(**kwargs)
    pr.create_project(SCOPE, project, [])
    return project


def make_event(pr: DynamoProjectRepository, f: Factory, project_id: str, **kwargs: Any) -> Any:
    event = f.event(project_id, **kwargs)
    assert pr.create_event(SCOPE, event, []) is True
    return event


def collect_pages(fetch: Callable[[str | None], Page[Any]]) -> list[Any]:
    """カーソルをたどって、すべてのページの項目をつなぐ。"""
    items: list[Any] = []
    cursor: str | None = None
    for _ in range(200):
        page = fetch(cursor)
        items.extend(page.items)
        cursor = page.next_cursor
        if cursor is None:
            return items
    raise AssertionError("ページングが終わらない")


# --------------------------------------------------------------------- Project


def test_project_を作ると_tag_と_info_も同時に保存される(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = f.project(tags=("art", "music"))
    pr.create_project(SCOPE, project, [info("会場", "公園"), info("参加費", "無料")])
    assert pr.get_project(SCOPE, project.project_id) == project
    assert [i.key for i in pr.list_info(SCOPE, Target(project.project_id)) or []] == [
        "会場",
        "参加費",
    ]
    assert [p.project_id for p in pr.list_projects(SCOPE, ["music"], 10, None).items] == [
        project.project_id
    ]


def test_同じ_project_id_で作り直すとトランザクションが失敗し何も増えない(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = f.project(tags=("a",))
    pr.create_project(SCOPE, project, [])
    with pytest.raises(RuntimeError):
        pr.create_project(SCOPE, project, [info("k")])
    assert pr.list_info(SCOPE, Target(project.project_id)) == []


def test_別の_owner_と_api_client_からは_project_に届かない(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f, tags=("a",))
    event = make_event(pr, f, project.project_id, tags=("a",))
    target = Target(project.project_id)
    event_target = Target(project.project_id, event.event_id)
    pr.put_info(SCOPE, target, "k", "v", f.now())
    pr.put_info(SCOPE, event_target, "k", "v", f.now())
    doc = f.document()
    pr.create_document(SCOPE, target, doc)
    for other in (OTHER_OWNER, OTHER_CLIENT):
        assert pr.get_project(other, project.project_id) is None
        assert pr.list_projects(other, [], 10, None).items == ()
        assert pr.list_projects(other, ["a"], 10, None).items == ()
        assert pr.update_project(other, project.project_id, "x", ("b",), f.now()) is None
        assert pr.delete_project(other, project.project_id, f.now()) is False
        assert pr.get_event(other, project.project_id, event.event_id) is None
        assert pr.list_events(other, project.project_id, [], 10, None) is None
        assert pr.search_events(other, ["a"], 10, None).items == ()
        assert pr.create_event(other, f.event(project.project_id), []) is False
        assert pr.put_info(other, target, "k2", "v", f.now()) is None
        assert pr.get_info(other, target, "k") is None
        assert pr.list_info(other, event_target) is None
        assert pr.delete_info(other, target, "k") is False
        assert pr.create_document(other, target, f.document()) is False
        assert pr.get_document(other, target, doc.document_id) is None
        assert pr.list_documents(other, target) is None
        assert pr.delete_document(other, target, doc.document_id) is False
        assert pr.load_context_sources(other, project.project_id, None) is None
    # 元の組からは変わらず見える
    assert pr.get_project(SCOPE, project.project_id) == project
    assert pr.get_info(SCOPE, target, "k") is not None


def test_project_の更新は渡した項目だけを変え_version_と_updated_at_が進む(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f, tags=("a",))
    later = f.now()
    updated = pr.update_project(SCOPE, project.project_id, "新しい名前", None, later)
    assert updated is not None
    assert (updated.name, updated.tags, updated.version) == ("新しい名前", ("a",), 2)
    assert updated.created_at == project.created_at
    assert updated.updated_at == later
    assert pr.get_project(SCOPE, project.project_id) == updated


def test_tag_の付け替えは変更後の検索にすぐ反映される(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f, tags=("a", "b"))
    other = make_project(pr, f, tags=("a",))
    pr.update_project(SCOPE, project.project_id, None, ("b", "c"), f.now())

    def ids(tags: list[str]) -> list[str]:
        return [p.project_id for p in pr.list_projects(SCOPE, tags, 10, None).items]

    assert ids(["a"]) == [other.project_id]
    assert ids(["b"]) == [project.project_id]
    assert ids(["c", "b"]) == [project.project_id]
    assert ids(["a", "b"]) == []
    pr.update_project(SCOPE, project.project_id, None, (), f.now())
    assert ids(["b"]) == [] and ids(["c"]) == []
    assert pr.get_project(SCOPE, project.project_id).tags == ()  # type: ignore[union-attr]


def test_存在しない_project_の更新は_none(pr: DynamoProjectRepository, f: Factory) -> None:
    assert pr.update_project(SCOPE, "prj_none", "x", None, f.now()) is None


def test_version_の競合は_3_回までやり直し_収まらなければ_concurrent_update_error(
    pr: DynamoProjectRepository, f: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = make_project(pr, f)
    real = pr._transact
    calls: list[int] = []

    def conflict_once(items: list[dict[str, Any]]) -> list[str] | None:
        calls.append(1)
        return ["ConditionalCheckFailed"] if len(calls) == 1 else real(items)

    monkeypatch.setattr(pr, "_transact", conflict_once)
    assert pr.update_project(SCOPE, project.project_id, "再試行", None, f.now()) is not None
    assert len(calls) == 2

    calls.clear()
    monkeypatch.setattr(
        pr, "_transact", lambda items: calls.append(1) or ["ConditionalCheckFailed"]
    )
    with pytest.raises(ConcurrentUpdateError):
        pr.update_project(SCOPE, project.project_id, "失敗", None, f.now())
    assert len(calls) == 3


def test_実際の_version_の食い違いでも更新が失敗して読み直す(
    pr: DynamoProjectRepository, f: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """読んだ後に別の更新が入ったとき、条件の失敗で取り消され、読み直して成功する。"""
    project = make_project(pr, f)
    real_get = pr._get_root
    state = {"first": True}

    def stale_then_fresh(scope: Scope, sk: str) -> dict[str, Any] | None:
        item = real_get(scope, sk)
        if state["first"] and item is not None:
            state["first"] = False
            pr.update_project(SCOPE, project.project_id, "割り込み", None, f.now())
        return item

    monkeypatch.setattr(pr, "_get_root", stale_then_fresh)
    result = pr.update_project(SCOPE, project.project_id, "最後", None, f.now())
    assert result is not None
    assert (result.name, result.version) == ("最後", 3)


def test_削除した_project_はどの操作からも見えない(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f, tags=("a",))
    event = make_event(pr, f, project.project_id, tags=("a",))
    target = Target(project.project_id)
    event_target = Target(project.project_id, event.event_id)
    pr.put_info(SCOPE, target, "k", "v", f.now())
    doc = f.document()
    pr.create_document(SCOPE, target, doc)
    assert pr.delete_project(SCOPE, project.project_id, f.now()) is True

    assert pr.delete_project(SCOPE, project.project_id, f.now()) is False
    assert pr.get_project(SCOPE, project.project_id) is None
    assert pr.list_projects(SCOPE, [], 10, None).items == ()
    assert pr.list_projects(SCOPE, ["a"], 10, None).items == ()
    assert pr.update_project(SCOPE, project.project_id, "x", None, f.now()) is None
    assert pr.get_event(SCOPE, project.project_id, event.event_id) is None
    assert pr.list_events(SCOPE, project.project_id, [], 10, None) is None
    assert pr.search_events(SCOPE, ["a"], 10, None).items == ()
    assert (
        pr.update_event(SCOPE, project.project_id, event.event_id, {"name": "x"}, f.now()) is None
    )
    assert pr.delete_event(SCOPE, project.project_id, event.event_id, f.now()) is False
    assert pr.create_event(SCOPE, f.event(project.project_id), []) is False
    for t in (target, event_target):
        assert pr.put_info(SCOPE, t, "k2", "v", f.now()) is None
        assert pr.get_info(SCOPE, t, "k") is None
        assert pr.list_info(SCOPE, t) is None
        assert pr.delete_info(SCOPE, t, "k") is False
        assert pr.create_document(SCOPE, t, f.document()) is False
        assert pr.list_documents(SCOPE, t) is None
    assert pr.get_document(SCOPE, target, doc.document_id) is None
    assert pr.load_context_sources(SCOPE, project.project_id, None) is None


# --------------------------------------------------------------------- Event


def test_event_の作成_取得_更新(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    starts = datetime(2027, 1, 9, 19, 0, tzinfo=JST)
    event = f.event(project.project_id, starts_at=starts, tags=("a",))
    assert pr.create_event(SCOPE, event, [info("会場", "公園")]) is True
    got = pr.get_event(SCOPE, project.project_id, event.event_id)
    assert got == event
    assert got.starts_at.utcoffset() == timedelta(hours=9)  # type: ignore[union-attr]
    assert got.ends_at is None  # type: ignore[union-attr]

    ends = starts + timedelta(hours=2)
    updated = pr.update_event(
        SCOPE,
        project.project_id,
        event.event_id,
        {"name": "本祭", "ends_at": ends, "starts_at": None, "tags": ("b",)},
        f.now(),
    )
    assert updated is not None
    assert (updated.name, updated.starts_at, updated.ends_at, updated.tags) == (
        "本祭",
        None,
        ends,
        ("b",),
    )
    assert updated.version == 2
    # 渡さない項目は変わらない
    again = pr.update_event(SCOPE, project.project_id, event.event_id, {"name": "最終"}, f.now())
    assert again is not None and again.ends_at == ends and again.tags == ("b",)
    with pytest.raises(ValueError):
        pr.update_event(SCOPE, project.project_id, event.event_id, {"project_id": "x"}, f.now())


def test_event_は_project_が合うときだけ届く(pr: DynamoProjectRepository, f: Factory) -> None:
    p1 = make_project(pr, f)
    p2 = make_project(pr, f)
    event = make_event(pr, f, p1.project_id)
    assert pr.get_event(SCOPE, p2.project_id, event.event_id) is None
    assert pr.update_event(SCOPE, p2.project_id, event.event_id, {"name": "x"}, f.now()) is None
    assert pr.delete_event(SCOPE, p2.project_id, event.event_id, f.now()) is False
    assert pr.get_event(SCOPE, p1.project_id, event.event_id) is not None


def test_存在しない_project_に_event_は作れない(pr: DynamoProjectRepository, f: Factory) -> None:
    assert pr.create_event(SCOPE, f.event("prj_none"), []) is False
    assert pr.get_event(SCOPE, "prj_none", "evt_none") is None


def test_event_の削除はその_event_と配下だけを見えなくする(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f)
    e1 = make_event(pr, f, project.project_id, tags=("a",))
    e2 = make_event(pr, f, project.project_id, tags=("a",))
    target = Target(project.project_id, e1.event_id)
    pr.put_info(SCOPE, target, "k", "v", f.now())
    doc = f.document()
    pr.create_document(SCOPE, target, doc)
    assert pr.delete_event(SCOPE, project.project_id, e1.event_id, f.now()) is True
    assert pr.delete_event(SCOPE, project.project_id, e1.event_id, f.now()) is False
    assert pr.get_event(SCOPE, project.project_id, e1.event_id) is None
    assert pr.get_info(SCOPE, target, "k") is None
    assert pr.list_info(SCOPE, target) is None
    assert pr.get_document(SCOPE, target, doc.document_id) is None
    assert pr.load_context_sources(SCOPE, project.project_id, e1.event_id) is None
    assert [e.event_id for e in pr.list_events(SCOPE, project.project_id, [], 10, None).items] == [  # type: ignore[union-attr]
        e2.event_id
    ]
    assert [e.event_id for e in pr.search_events(SCOPE, ["a"], 10, None).items] == [e2.event_id]
    assert pr.get_event(SCOPE, project.project_id, e2.event_id) is not None


def test_event_の_tag_検索は_project_内と_owner_全体で働く(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    p1 = make_project(pr, f)
    p2 = make_project(pr, f)
    a = make_event(pr, f, p1.project_id, tags=("x", "y"))
    b = make_event(pr, f, p1.project_id, tags=("x",))
    c = make_event(pr, f, p2.project_id, tags=("x", "y"))
    make_event(pr, f, p2.project_id, tags=("y",))

    def ids(page: Page[Any] | None) -> set[str]:
        assert page is not None
        return {e.event_id for e in page.items}

    assert ids(pr.list_events(SCOPE, p1.project_id, ["x"], 10, None)) == {a.event_id, b.event_id}
    assert ids(pr.list_events(SCOPE, p1.project_id, ["x", "y"], 10, None)) == {a.event_id}
    assert ids(pr.search_events(SCOPE, ["x", "y"], 10, None)) == {a.event_id, c.event_id}
    assert {e.project_id for e in pr.search_events(SCOPE, ["x"], 10, None).items} == {
        p1.project_id,
        p2.project_id,
    }
    with pytest.raises(ValueError):
        pr.search_events(SCOPE, [], 10, None)
    # Project を削除すると、その Event は Owner 全体の検索から消える
    pr.delete_project(SCOPE, p2.project_id, f.now())
    assert ids(pr.search_events(SCOPE, ["x", "y"], 10, None)) == {a.event_id}


# --------------------------------------------------------------------- Info


def test_info_の登録は新規なら_true_上書きなら_false_created_at_を保つ(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id)
    t1, t2 = f.now(), f.now()
    first = pr.put_info(SCOPE, target, "会場", "公園", t1)
    second = pr.put_info(SCOPE, target, "会場", "ホール", t2)
    assert first is not None and second is not None
    assert first[1] is True and second[1] is False
    item = second[0]
    assert (item.value, item.created_at, item.updated_at) == ("ホール", t1, t2)
    assert pr.get_info(SCOPE, target, "会場") == item
    assert pr.get_info(SCOPE, target, "ない") is None


def test_info_の一覧は_key_の昇順で_event_の_info_と混ざらない(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f)
    event = make_event(pr, f, project.project_id)
    target = Target(project.project_id)
    event_target = Target(project.project_id, event.event_id)
    for key in ("b", "a#x", "会場", "A"):
        pr.put_info(SCOPE, target, key, "v", f.now())
    pr.put_info(SCOPE, event_target, "e", "v", f.now())
    assert [i.key for i in pr.list_info(SCOPE, target) or []] == ["A", "a#x", "b", "会場"]
    assert [i.key for i in pr.list_info(SCOPE, event_target) or []] == ["e"]


def test_info_の削除は_204_相当で_再度は_false(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id)
    pr.put_info(SCOPE, target, "k", "v", f.now())
    assert pr.delete_info(SCOPE, target, "k") is True
    assert pr.delete_info(SCOPE, target, "k") is False
    assert pr.get_info(SCOPE, target, "k") is None


def test_info_は_100_件まで_上書きは上限でも通る(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id)
    for i in range(100):
        assert pr.put_info(SCOPE, target, f"k{i:03d}", "v", f.now()) is not None
    with pytest.raises(LimitExceededError):
        pr.put_info(SCOPE, target, "k100", "v", f.now())
    overwritten = pr.put_info(SCOPE, target, "k050", "new", f.now())
    assert overwritten is not None and overwritten[1] is False
    assert len(pr.list_info(SCOPE, target) or []) == 100
    # 上限は持ち主ごと
    event = make_event(pr, f, project.project_id)
    assert pr.put_info(SCOPE, Target(project.project_id, event.event_id), "k", "v", f.now())


def test_存在しない_event_の_info_は_404_相当(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id, "evt_none")
    assert pr.put_info(SCOPE, target, "k", "v", f.now()) is None
    assert pr.get_info(SCOPE, target, "k") is None
    assert pr.list_info(SCOPE, target) is None
    assert pr.delete_info(SCOPE, target, "k") is False


# --------------------------------------------------------------------- Document


def test_document_の作成_一覧_取得_更新_削除(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id)
    d1, d2 = f.document("一", "あ"), f.document("二", "い")
    assert pr.create_document(SCOPE, target, d2) is True
    assert pr.create_document(SCOPE, target, d1) is True
    assert [d.document_id for d in pr.list_documents(SCOPE, target) or []] == [
        d1.document_id,
        d2.document_id,
    ]
    assert pr.get_document(SCOPE, target, d1.document_id) == d1
    later = f.now()
    updated = pr.update_document(SCOPE, target, d1.document_id, None, "更新後", later)
    assert updated is not None
    assert (updated.title, updated.body, updated.created_at, updated.updated_at) == (
        "一",
        "更新後",
        d1.created_at,
        later,
    )
    assert pr.update_document(SCOPE, target, "doc_none", "x", None, f.now()) is None
    assert pr.get_document(SCOPE, target, "doc_none") is None
    assert pr.delete_document(SCOPE, target, d1.document_id) is True
    assert pr.delete_document(SCOPE, target, d1.document_id) is False
    assert pr.get_document(SCOPE, target, d1.document_id) is None


def test_document_の一覧は_id_の順ではなく作成の古い順(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    """同じミリ秒に作った Document は、ULID の乱数部分で ID の順が作成の順と逆になりうる。"""
    project = make_project(pr, f)
    target = Target(project.project_id)
    at = f.now()
    first = Document("doc_01KZ0000000000000000000ZZZ", "先", "あ", at, at)
    second = Document(
        "doc_01KZ0000000000000000000AAA",
        "後",
        "い",
        at + timedelta(microseconds=10),
        at + timedelta(microseconds=10),
    )
    same_time = Document("doc_01KZ0000000000000000000MMM", "同時", "う", at, at)
    for document in (second, first, same_time):
        assert pr.create_document(SCOPE, target, document) is True
    listed = pr.list_documents(SCOPE, target) or []
    # 作成日時の古い順。作成日時が同じなら Document_ID の順
    assert [d.title for d in listed] == ["同時", "先", "後"]


def test_document_は_20_件まで(pr: DynamoProjectRepository, f: Factory) -> None:
    project = make_project(pr, f)
    target = Target(project.project_id)
    for _ in range(20):
        assert pr.create_document(SCOPE, target, f.document()) is True
    with pytest.raises(LimitExceededError):
        pr.create_document(SCOPE, target, f.document())
    event = make_event(pr, f, project.project_id)
    assert pr.create_document(SCOPE, Target(project.project_id, event.event_id), f.document())


def test_event_の_document_は_project_の_document_と混ざらない(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f)
    event = make_event(pr, f, project.project_id)
    target = Target(project.project_id)
    event_target = Target(project.project_id, event.event_id)
    pd, ed = f.document("P"), f.document("E")
    pr.create_document(SCOPE, target, pd)
    pr.create_document(SCOPE, event_target, ed)
    assert [d.title for d in pr.list_documents(SCOPE, target) or []] == ["P"]
    assert [d.title for d in pr.list_documents(SCOPE, event_target) or []] == ["E"]
    assert pr.get_document(SCOPE, target, ed.document_id) is None


# --------------------------------------------------------------------- 生成の材料


def test_context_の材料は_project_と_event_の_info_と_document_を返す(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    project = make_project(pr, f)
    event = make_event(pr, f, project.project_id)
    target = Target(project.project_id)
    event_target = Target(project.project_id, event.event_id)
    pr.put_info(SCOPE, target, "p", "1", f.now())
    pr.put_info(SCOPE, event_target, "e", "2", f.now())
    pr.create_document(SCOPE, target, f.document("P"))
    pr.create_document(SCOPE, event_target, f.document("E"))

    with_event = pr.load_context_sources(SCOPE, project.project_id, event.event_id)
    assert with_event is not None and with_event.event == event
    assert [i.key for i in with_event.project_info] == ["p"]
    assert [i.key for i in with_event.event_info] == ["e"]
    assert [d.title for d in with_event.project_documents] == ["P"]
    assert [d.title for d in with_event.event_documents] == ["E"]

    without = pr.load_context_sources(SCOPE, project.project_id, None)
    assert without is not None and without.event is None
    assert without.event_info == () and without.event_documents == ()
    assert pr.load_context_sources(SCOPE, project.project_id, "evt_none") is None


# --------------------------------------------------------------------- ページングとカーソル


def test_project_の一覧は新しい順で_カーソルをたどると重複も漏れもない(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    projects = [make_project(pr, f) for _ in range(7)]
    deleted = projects[3]
    pr.delete_project(SCOPE, deleted.project_id, f.now())
    expected = [p.project_id for p in reversed(projects) if p is not deleted]
    for limit in (1, 2, 3, 6, 10):
        got = collect_pages(lambda c, n=limit: pr.list_projects(SCOPE, [], n, c))
        assert [p.project_id for p in got] == expected
    page = pr.list_projects(SCOPE, [], 6, None)
    assert page.next_cursor is None  # 6 件で、次がない
    assert pr.list_projects(SCOPE, [], 5, None).next_cursor is not None


def test_tag_検索のページングも重複も漏れもない(pr: DynamoProjectRepository, f: Factory) -> None:
    made = [make_project(pr, f, tags=("a", "b") if i % 2 == 0 else ("a",)) for i in range(9)]
    expected = [p.project_id for p in reversed(made) if "b" in p.tags]
    got = collect_pages(lambda c: pr.list_projects(SCOPE, ["b", "a"], 2, c))
    assert [p.project_id for p in got] == expected


def test_削除済みが多く続いても_ページは短くてもカーソルで最後まで読める(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    made = [make_project(pr, f, tags=("a",)) for _ in range(30)]
    for project in made[5:]:  # 新しい 25 件を削除
        pr.delete_project(SCOPE, project.project_id, f.now())
    got = collect_pages(lambda c: pr.list_projects(SCOPE, ["a"], 2, c))
    assert [p.project_id for p in got] == [p.project_id for p in reversed(made[:5])]


def test_不正なカーソルは_invalid_cursor_error(pr: DynamoProjectRepository, f: Factory) -> None:
    for _ in range(3):
        make_project(pr, f, tags=("a",))
    cursor = pr.list_projects(SCOPE, [], 1, None).next_cursor
    assert cursor is not None
    body, signature = cursor.split(".")
    tampered = [
        body + "x." + signature,
        body + "." + signature[:-2] + "AA",
        "not-a-cursor",
        "",
        f"{body}.",
    ]
    for bad in tampered:
        with pytest.raises(InvalidCursorError):
            pr.list_projects(SCOPE, [], 1, bad)
    # 別の Owner、別の API_Client、別の検索条件、別の操作では使えない
    with pytest.raises(InvalidCursorError):
        pr.list_projects(OTHER_OWNER, [], 1, cursor)
    with pytest.raises(InvalidCursorError):
        pr.list_projects(OTHER_CLIENT, [], 1, cursor)
    with pytest.raises(InvalidCursorError):
        pr.list_projects(SCOPE, ["a"], 1, cursor)
    project = make_project(pr, f)
    with pytest.raises(InvalidCursorError):
        pr.list_events(SCOPE, project.project_id, [], 1, cursor)
    # 正しいカーソルは使える
    assert pr.list_projects(SCOPE, [], 1, cursor).items


def test_署名鍵が違うカーソルは使えない(table: Any, f: Factory) -> None:
    a = DynamoProjectRepository(table, cursor_secret=b"secret-a")
    b = DynamoProjectRepository(table, cursor_secret=b"secret-b")
    for _ in range(3):
        a.create_project(SCOPE, f.project(), [])
    cursor = a.list_projects(SCOPE, [], 1, None).next_cursor
    assert cursor is not None
    with pytest.raises(InvalidCursorError):
        b.list_projects(SCOPE, [], 1, cursor)


def test_署名鍵がなければカーソルを作れない(table: Any, f: Factory) -> None:
    repo = DynamoProjectRepository(table)
    for _ in range(3):
        repo.create_project(SCOPE, f.project(), [])
    with pytest.raises(RuntimeError):
        repo.list_projects(SCOPE, [], 1, None)


def test_limit_の範囲外は_value_error(pr: DynamoProjectRepository) -> None:
    for bad in (0, 101):
        with pytest.raises(ValueError):
            pr.list_projects(SCOPE, [], bad, None)
