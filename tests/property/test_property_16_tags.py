"""Property 16: Tag の正規化は冪等で、検索はモデル（Python の集合の積）と一致する
正規化はメモリ上で、検索は moto の DynamoDB（ProjectRepository）に対して確かめる。
**Validates: Requirements 6.1, 6.2, 6.4**
"""

from __future__ import annotations

import itertools

from hypothesis import given, settings
from hypothesis import strategies as st

from message_api.domain.models import Scope
from message_api.domain.tags import (
    InvalidTagError,
    normalize_search_tags,
    normalize_tag,
    normalize_tags,
)
from tests.integration.project_support import Factory, repository

_texts = st.text(max_size=70)


@given(_texts)
def test_正規化は冪等(value: str) -> None:
    try:
        once = normalize_tag(value)
    except InvalidTagError:
        return
    assert normalize_tag(once) == once


@given(_texts)
def test_正規化後の_tag_は規則を満たす(value: str) -> None:
    try:
        tag = normalize_tag(value)
    except InvalidTagError:
        return
    assert 1 <= len(tag) <= 50
    assert "#" not in tag
    assert tag == tag.strip()


@given(st.text(alphabet="abcxyzＡＢＣ０１２ #", max_size=8), st.sampled_from(["", " ", "#", " # "]))
def test_空白と先頭のシャープの有無で結果が変わらない(value: str, decoration: str) -> None:
    try:
        plain = normalize_tag(value)
    except InvalidTagError:
        return
    try:
        decorated = normalize_tag(decoration + value + " ")
    except InvalidTagError:
        return
    assert decorated == plain


@given(st.lists(_texts, max_size=30))
def test_tags_は昇順で重複がなく_各要素は正規化済み(values: list[str]) -> None:
    try:
        tags = normalize_tags(values)
    except InvalidTagError:
        return
    assert list(tags) == sorted(set(tags))
    assert all(normalize_tag(tag) == tag for tag in tags)
    expected = set()
    for value in values:
        expected.add(normalize_tag(value))
    assert set(tags) == expected


# --- 検索（moto）: モデルは Python の集合の積 ---

_TAG_POOL = ["a", "b", "c", "d"]
_tag_sets = st.lists(st.sampled_from(_TAG_POOL), max_size=4, unique=True)
_owner_counter = itertools.count(1)


@st.composite
def _search_cases(draw: st.DrawFn):  # type: ignore[no-untyped-def]
    """対象ごとの Tag、付け替え後の Tag、検索の Tag、削除する対象。"""
    count = draw(st.integers(1, 6))
    initial = [tuple(sorted(draw(_tag_sets))) for _ in range(count)]
    retagged = [draw(st.one_of(st.none(), _tag_sets)) for _ in range(count)]
    deleted = [draw(st.booleans()) for _ in range(count)]
    query = draw(st.lists(st.sampled_from(_TAG_POOL), min_size=1, max_size=3))
    limit = draw(st.integers(1, 4))
    return initial, retagged, deleted, query, limit


@settings(max_examples=100)
@given(_search_cases())
def test_project_の_tag_検索は付け替えと削除の後も集合の積と一致する(case) -> None:  # type: ignore[no-untyped-def]
    initial, retagged, deleted, query, limit = case
    with repository() as repo:
        scope = Scope("client-a", f"owner-{next(_owner_counter)}")
        factory = Factory()
        model: dict[str, set[str]] = {}
        projects = []
        for tags in initial:
            project = factory.project(tags=tags)
            repo.create_project(scope, project, [])
            projects.append(project)
            model[project.project_id] = set(tags)
        for project, new_tags, is_deleted in zip(projects, retagged, deleted, strict=True):
            if new_tags is not None:
                normalized = normalize_tags(new_tags)
                repo.update_project(scope, project.project_id, None, normalized, factory.now())
                model[project.project_id] = set(normalized)
            if is_deleted:
                repo.delete_project(scope, project.project_id, factory.now())
                del model[project.project_id]
        wanted = set(normalize_search_tags(query))
        expected = [
            p.project_id
            for p in reversed(projects)
            if p.project_id in model and wanted <= model[p.project_id]
        ]
        got = []
        cursor = None
        while True:
            page = repo.list_projects(scope, normalize_search_tags(query), limit, cursor)
            got.extend(p.project_id for p in page.items)
            cursor = page.next_cursor
            if cursor is None:
                break
        assert got == expected


@settings(max_examples=100)
@given(_search_cases())
def test_event_の_tag_検索も集合の積と一致する(case) -> None:  # type: ignore[no-untyped-def]
    initial, retagged, deleted, query, limit = case
    with repository() as repo:
        scope = Scope("client-a", f"owner-{next(_owner_counter)}")
        factory = Factory()
        project = factory.project()
        repo.create_project(scope, project, [])
        model: dict[str, set[str]] = {}
        events = []
        for tags in initial:
            event = factory.event(project.project_id, tags=tags)
            repo.create_event(scope, event, [])
            events.append(event)
            model[event.event_id] = set(tags)
        for event, new_tags, is_deleted in zip(events, retagged, deleted, strict=True):
            if new_tags is not None:
                normalized = normalize_tags(new_tags)
                repo.update_event(
                    scope, project.project_id, event.event_id, {"tags": normalized}, factory.now()
                )
                model[event.event_id] = set(normalized)
            if is_deleted:
                repo.delete_event(scope, project.project_id, event.event_id, factory.now())
                del model[event.event_id]
        tags = normalize_search_tags(query)
        wanted = set(tags)
        expected = [
            e.event_id
            for e in reversed(events)
            if e.event_id in model and wanted <= model[e.event_id]
        ]
        for run in (
            lambda c: repo.search_events(scope, tags, limit, c),
            lambda c: repo.list_events(scope, project.project_id, tags, limit, c),
        ):
            got = []
            cursor = None
            while True:
                page = run(cursor)
                assert page is not None
                got.extend(e.event_id for e in page.items)
                cursor = page.next_cursor
                if cursor is None:
                    break
            assert got == expected
