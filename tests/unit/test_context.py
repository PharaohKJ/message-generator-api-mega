"""Context の組み立て（domain/context.py）と曜日の注記のユニットテスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from message_api.domain.context import TRUNCATION_MARK, assemble_context
from message_api.domain.datetime_format import annotate_iso_value
from message_api.domain.models import Document, Event, InfoItem, Project

T0 = datetime(2026, 1, 1, tzinfo=UTC)
PROJECT = Project("prj_1", "夏祭り", (), 1, T0, T0)


def make_event(**kwargs: object) -> Event:
    values: dict[str, object] = {
        "event_id": "evt_1",
        "project_id": "prj_1",
        "name": "前夜祭",
        "starts_at": datetime(2027, 1, 9, 19, 0, tzinfo=timezone(timedelta(hours=9))),
        "ends_at": None,
        "tags": (),
        "version": 1,
        "created_at": T0,
        "updated_at": T0,
    }
    values.update(kwargs)
    return Event(**values)  # type: ignore[arg-type]


def info(key: str, value: str) -> InfoItem:
    return InfoItem(key, value, T0, T0)


def doc(doc_id: str, title: str, body: str, minutes: int = 0) -> Document:
    created = T0 + timedelta(minutes=minutes)
    return Document(doc_id, title, body, created, created)


def test_予算に収まるときはすべて入り_省略も切り詰めもない() -> None:
    ctx = assemble_context(
        PROJECT,
        make_event(),
        [info("b", "2")],
        [info("a", "1")],
        [doc("d1", "P", "x")],
        [doc("d2", "E", "y")],
        output_language="ja",
    )
    assert [(i.kind, i.name) for i in ctx.items] == [
        ("event_info", "a"),
        ("project_info", "b"),
        ("event_document", "E"),
        ("project_document", "P"),
    ]
    assert ctx.omitted == ()
    assert ctx.truncated is False


def test_見出しは常に入り_event_の日時は曜日つき() -> None:
    ctx = assemble_context(PROJECT, make_event(), [], [], [], [], output_language="ja")
    assert ctx.event is not None
    assert ctx.event.name == "前夜祭"
    assert ctx.event.starts_at == "2027-01-09 (土) 19:00 (+09:00)"
    assert ctx.event.ends_at is None
    assert ctx.used_chars == len("夏祭り") + len("前夜祭") + len(ctx.event.starts_at)


def test_event_を指定しないときは_event_の内容が入らない() -> None:
    ctx = assemble_context(
        PROJECT,
        None,
        [info("p", "1")],
        [info("e", "2")],
        [],
        [doc("d", "E", "y")],
        output_language="ja",
    )
    assert ctx.event is None
    assert [i.name for i in ctx.items] == ["p"]


def test_iso_の日付の_info_は曜日つきになり文字数もその長さで数える() -> None:
    ctx = assemble_context(
        PROJECT, None, [info("開催日", "2026-05-10")], [], [], [], output_language="ja"
    )
    assert ctx.items[0].text == "2026-05-10 (日)"
    assert ctx.used_chars == len("夏祭り") + len("開催日") + len("2026-05-10 (日)")


def test_info_は収まらないと切り詰めずに省き_それ以降もすべて省く() -> None:
    big = info("a", "x" * 50)
    ctx = assemble_context(
        PROJECT,
        None,
        [big, info("b", "y")],
        [],
        [],
        [],
        budget_chars=len("夏祭り") + 10,
        output_language="ja",
    )
    assert ctx.items == ()
    assert [o.name for o in ctx.omitted] == ["a", "b"]
    assert ctx.truncated is True


def test_上位が省かれたら小さい下位の項目も入れない() -> None:
    ctx = assemble_context(
        PROJECT,
        make_event(starts_at=None),
        [info("p", "z")],
        [info("e", "x" * 100)],
        [],
        [],
        budget_chars=len("夏祭り") + len("前夜祭") + 20,
        output_language="ja",
    )
    assert ctx.items == ()
    assert [(o.kind, o.name) for o in ctx.omitted] == [("event_info", "e"), ("project_info", "p")]


def test_document_は_4000_文字で切り印を付ける() -> None:
    ctx = assemble_context(
        PROJECT, None, [], [], [doc("d", "T", "あ" * 5000)], [], output_language="ja"
    )
    item = ctx.items[0]
    assert item.truncated is True
    assert item.text == "あ" * 4000 + TRUNCATION_MARK
    assert ctx.used_chars == len("夏祭り") + len("T") + 4000


def test_残りが_300_文字以上なら収まらない_document_を残りまで切って入れる() -> None:
    budget = len("夏祭り") + len("T") + 300
    ctx = assemble_context(
        PROJECT,
        None,
        [],
        [],
        [doc("d", "T", "あ" * 1000), doc("e", "U", "い")],
        [],
        budget_chars=budget,
        output_language="ja",
    )
    assert ctx.items[0].text == "あ" * 300 + TRUNCATION_MARK
    assert ctx.items[0].truncated is True
    assert ctx.used_chars == budget
    assert [o.name for o in ctx.omitted] == ["U"]


def test_残りが_300_文字に満たない_document_は入れない() -> None:
    budget = len("夏祭り") + len("T") + 299
    ctx = assemble_context(
        PROJECT,
        None,
        [],
        [],
        [doc("d", "T", "あ" * 1000)],
        [],
        budget_chars=budget,
        output_language="ja",
    )
    assert ctx.items == ()
    assert [o.name for o in ctx.omitted] == ["T"]


def test_document_は作成の古い順_同時刻は_id_順() -> None:
    docs = [doc("d3", "三", "x", 2), doc("d2", "二", "x", 1), doc("d1", "一", "x", 1)]
    ctx = assemble_context(PROJECT, None, [], [], docs, [], output_language="ja")
    assert [i.name for i in ctx.items] == ["一", "二", "三"]


def test_同じ入力から同じ結果になる() -> None:
    args = (PROJECT, make_event(), [info("b", "2")], [info("a", "1")], [doc("d", "P", "x")], [])
    assert assemble_context(*args, output_language="ja") == assemble_context(
        *args, output_language="ja"
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-05-10", "2026-05-10 (日)"),
        ("2026-05-11", "2026-05-11 (月)"),
        ("2026-05-10T09:00", "2026-05-10 (日) 09:00"),
        ("2026-05-10T09:00:30.123+09:00", "2026-05-10 (日) 09:00:30.123+09:00"),
        ("2026-05-10T23:59Z", "2026-05-10 (日) 23:59Z"),
    ],
)
def test_iso_の値には曜日を添える(value: str, expected: str) -> None:
    assert annotate_iso_value(value, language="ja") == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-05-10", "2026-05-10 (Sun)"),
        ("2026-05-16T09:00+09:00", "2026-05-16 (Sat) 09:00+09:00"),
    ],
)
def test_iso_の値の曜日は出力言語の表記にする(value: str, expected: str) -> None:
    assert annotate_iso_value(value, language="en") == expected
    assert annotate_iso_value(value, language="en-US") == expected


def test_出力言語が_en_なら_event_の日時と_info_の曜日は英語の表記になる() -> None:
    event = make_event(ends_at=datetime(2027, 1, 10, 21, 0, tzinfo=timezone(timedelta(hours=9))))
    ctx = assemble_context(
        PROJECT,
        event,
        [info("締切", "2027-01-08")],
        [info("開催日", "2027-01-09")],
        [],
        [],
        output_language="en",
    )
    assert ctx.event is not None
    assert ctx.event.starts_at == "2027-01-09 (Sat) 19:00 (+09:00)"
    assert ctx.event.ends_at == "2027-01-10 (Sun) 21:00 (+09:00)"
    assert [i.text for i in ctx.items] == ["2027-01-09 (Sat)", "2027-01-08 (Fri)"]
    ja = assemble_context(
        PROJECT, event, [], [info("開催日", "2027-01-09")], [], [], output_language="ja"
    )
    assert ja.event is not None and ja.event.starts_at == "2027-01-09 (土) 19:00 (+09:00)"
    assert [i.text for i in ja.items] == ["2027-01-09 (土)"]


@pytest.mark.parametrize(
    "value",
    [
        "5月10日",
        "2026/05/10",
        "2026-5-10",
        "2026-02-30",
        "2026-05-10T24:00",
        "2026-05-10 09:00",
        "開催は2026-05-10です",
        "2026-05-10 ",
        "",
        "２０２６-０５-１０",
    ],
)
def test_iso_以外の値や存在しない日付は変えない(value: str) -> None:
    assert annotate_iso_value(value, language="ja") == value
