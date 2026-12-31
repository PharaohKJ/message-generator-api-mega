"""Property 17: Context の組み立ては予算と優先順を守る
(a) 使う文字数は予算以下、(b) 予算に収まるときはすべて入り omitted が空（下の 2 つ目のテスト）、
(c) 入る項目は優先順の先頭から連続する、(d) 同じ入力から同じ結果、
(e) omitted と入る項目で全項目が 1 回ずつ現れる。
**Validates: Requirements 8.6, 8.7, 8.8**
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hypothesis import given
from hypothesis import strategies as st

from message_api.domain.context import assemble_context
from message_api.domain.models import Document, Event, InfoItem, Project

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PROJECT = Project("prj_1", "プロジェクト", (), 1, T0, T0)
EVENT = Event("evt_1", "prj_1", "イベント", None, None, (), 1, T0, T0)
_text = st.text(alphabet="あいうabc12-: ", min_size=1, max_size=400)
_name = st.text(alphabet="あいうabc", min_size=1, max_size=12)


@st.composite
def _infos(draw: st.DrawFn, prefix: str) -> list[InfoItem]:
    keys = draw(st.lists(_name, max_size=6, unique=True))
    return [InfoItem(f"{prefix}{k}", draw(_text), T0, T0) for k in keys]


@st.composite
def _documents(draw: st.DrawFn, prefix: str) -> list[Document]:
    sizes = draw(st.lists(st.integers(1, 6000), max_size=5))
    docs = []
    for index, size in enumerate(sizes):
        created = T0 + timedelta(minutes=index)
        docs.append(
            Document(f"{prefix}{index}", f"{prefix}文書{index}", "あ" * size, created, created)
        )
    return docs


_inputs = st.tuples(_infos("p"), _infos("e"), _documents("p"), _documents("e"), st.booleans())
_budgets = st.integers(min_value=100, max_value=14_000)


def _expected_order(pi, ei, pd, ed, with_event):  # type: ignore[no-untyped-def]
    names = []
    if with_event:
        names += [("event_info", i.key) for i in sorted(ei, key=lambda x: x.key)]
    names += [("project_info", i.key) for i in sorted(pi, key=lambda x: x.key)]
    if with_event:
        names += [("event_document", d.title) for d in ed]
    names += [("project_document", d.title) for d in pd]
    return names


@given(_inputs, _budgets)
def test_context_は予算と優先順を守る(inputs, budget):  # type: ignore[no-untyped-def]
    pi, ei, pd, ed, with_event = inputs
    event = EVENT if with_event else None
    ctx = assemble_context(
        PROJECT, event, pi, ei, pd, ed, budget_chars=budget, output_language="ja"
    )
    expected = _expected_order(pi, ei, pd, ed, with_event)
    included = [(i.kind, i.name) for i in ctx.items]
    omitted = [(o.kind, o.name) for o in ctx.omitted]
    # (a) 予算以下
    assert ctx.used_chars <= budget
    # (c) 入る項目は優先順の先頭から連続し、(e) 省略と合わせて全項目が 1 回ずつ現れる
    assert included == expected[: len(included)]
    assert included + omitted == expected
    # (d) 決定的
    assert ctx == assemble_context(
        PROJECT, event, pi, ei, pd, ed, budget_chars=budget, output_language="ja"
    )


@given(_inputs)
def test_十分な予算ならすべて入り_省略も切り詰めもない(inputs):  # type: ignore[no-untyped-def]
    pi, ei, pd, ed, with_event = inputs
    ctx = assemble_context(
        PROJECT,
        EVENT if with_event else None,
        pi,
        ei,
        pd,
        ed,
        budget_chars=10**9,
        document_cap_chars=10**9,
        output_language="ja",
    )
    assert ctx.omitted == ()
    assert not any(i.truncated for i in ctx.items)
    assert len(ctx.items) == len(_expected_order(pi, ei, pd, ed, with_event))
