"""Property 19: Info の登録は冪等で、一覧は key の昇順（key は一意）
**Validates: Requirements 4.1, 4.5**
"""

from __future__ import annotations

import itertools

from hypothesis import given, settings
from hypothesis import strategies as st

from message_api.domain.models import Scope, Target
from tests.integration.project_support import Factory, repository

_owner_counter = itertools.count(1)
_keys = st.text(alphabet="abAB会場費#- 1", min_size=1, max_size=6)
_values = st.text(alphabet="あいうabc", min_size=1, max_size=10)
_puts = st.lists(st.tuples(_keys, _values), min_size=1, max_size=12)


@settings(max_examples=100)
@given(_puts, st.booleans())
def test_info_を_2_回登録しても_1_回と同じで_一覧は_key_の昇順(puts, on_event) -> None:  # type: ignore[no-untyped-def]
    with repository() as repo:
        scope = Scope("client-a", f"owner-{next(_owner_counter)}")
        factory = Factory()
        project = factory.project()
        repo.create_project(scope, project, [])
        event = factory.event(project.project_id)
        repo.create_event(scope, event, [])
        target = Target(project.project_id, event.event_id if on_event else None)

        model: dict[str, str] = {}
        for key, value in puts:
            repo.put_info(scope, target, key, value, factory.now())
            model[key] = value
        once = [(i.key, i.value, i.created_at) for i in repo.list_info(scope, target) or []]

        for key, value in puts:  # 同じ内容をもう一度登録する
            result = repo.put_info(scope, target, key, value, factory.now())
            assert result is not None and result[1] is False
        twice = [(i.key, i.value, i.created_at) for i in repo.list_info(scope, target) or []]

        assert [k for k, _, _ in twice] == sorted(model)
        assert len({k for k, _, _ in twice}) == len(twice)
        assert [(k, v) for k, v, _ in twice] == sorted(model.items())
        assert once == twice  # 値と created_at は 1 回目のまま
