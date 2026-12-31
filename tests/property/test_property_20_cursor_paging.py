"""Property 20: カーソルによるページングは、条件に合う項目を重複も漏れもなく 1 回ずつ返す
Project の一覧、Tag 検索、Event の一覧と検索のどれでも成り立つ（P8 の一般化）。
**Validates: Requirements 2.6, 6.7**
"""

from __future__ import annotations

import itertools

from hypothesis import given, settings
from hypothesis import strategies as st

from message_api.domain.models import Scope
from tests.integration.project_support import Factory, repository

_owner_counter = itertools.count(1)
_cases = st.tuples(
    st.lists(st.tuples(st.booleans(), st.booleans()), min_size=0, max_size=14),
    st.integers(1, 6),
)


@settings(max_examples=100)
@given(_cases)
def test_project_と_event_のページングは重複も漏れもない(case) -> None:  # type: ignore[no-untyped-def]
    flags, limit = case
    with repository() as repo:
        scope = Scope("client-a", f"owner-{next(_owner_counter)}")
        factory = Factory()
        parent = factory.project()
        repo.create_project(scope, parent, [])
        projects, events = [], []
        for tagged, deleted in flags:
            tags = ("t",) if tagged else ()
            project = factory.project(tags=tags)
            repo.create_project(scope, project, [])
            event = factory.event(parent.project_id, tags=tags)
            repo.create_event(scope, event, [])
            if deleted:
                repo.delete_project(scope, project.project_id, factory.now())
                repo.delete_event(scope, parent.project_id, event.event_id, factory.now())
            else:
                projects.append(project)
                events.append(event)

        def pages(fetch):  # type: ignore[no-untyped-def]
            got, cursor = [], None
            for _ in range(100):
                page = fetch(cursor)
                assert 0 <= len(page.items) <= limit
                got.extend(page.items)
                cursor = page.next_cursor
                if cursor is None:
                    return got
            raise AssertionError("ページングが終わらない")

        all_projects = [p.project_id for p in reversed(projects)] + [parent.project_id]
        # 親の Project は最初に作ったので、新しい順では最後
        got = pages(lambda c: repo.list_projects(scope, [], limit, c))
        assert [p.project_id for p in got] == all_projects

        tagged_projects = [p.project_id for p in reversed(projects) if p.tags]
        got = pages(lambda c: repo.list_projects(scope, ["t"], limit, c))
        assert [p.project_id for p in got] == tagged_projects

        all_events = [e.event_id for e in reversed(events)]
        got = pages(lambda c: repo.list_events(scope, parent.project_id, [], limit, c))
        assert [e.event_id for e in got] == all_events

        tagged_events = [e.event_id for e in reversed(events) if e.tags]
        got = pages(lambda c: repo.list_events(scope, parent.project_id, ["t"], limit, c))
        assert [e.event_id for e in got] == tagged_events
        got = pages(lambda c: repo.search_events(scope, ["t"], limit, c))
        assert [e.event_id for e in got] == tagged_events
