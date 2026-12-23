"""Property 4: 日時・URL の照合は定めた規則どおりに判定する

本文の日付・時刻・URL と Event_Info の照合（find_consistency_warnings）を、
さまざまな表記で組み立てた本文に対するメタモルフィックなプロパティで確かめる。

**Validates: Requirements 12.2, 12.3, 12.4, 12.5, 12.8, 12.9**
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st

from message_api.domain.consistency import find_consistency_warnings
from message_api.domain.enums import (
    ConsistencyKind,
    ConsistencyTarget,
    ConsistencyValueType,
)
from message_api.domain.models import EventInfo

# ---------------------------------------------------------------------------
# 戦略
# ---------------------------------------------------------------------------

_FULLWIDTH = str.maketrans("0123456789", "０１２３４５６７８９")

_TZS = [
    timezone(timedelta(hours=9)),
    UTC,
    timezone(timedelta(hours=-5)),
    timezone(timedelta(hours=5, minutes=30)),
]

# 日付・時刻・URL を含まない文（絵文字を入れてコードポイント単位の位置も確かめる）
_FILLERS = [
    "イベントのご案内です",
    "皆さまのご参加をお待ちしています",
    "詳細は次のとおりです😀",
    "Please join us",
    "開催場所は会場Aです🎉🎉",
]


@st.composite
def start_datetimes(draw, *, max_day: int = 28) -> datetime:
    """タイムゾーン付きの日時を作る。日は暦の上で必ず存在する範囲にする。"""
    return datetime(
        draw(st.integers(2001, 2098)),
        draw(st.integers(1, 12)),
        draw(st.integers(1, max_day)),
        draw(st.integers(0, 23)),
        draw(st.integers(0, 59)),
        tzinfo=draw(st.sampled_from(_TZS)),
    )


def _fw(text: str, fullwidth: bool, colon: bool = False) -> str:
    """必要なら数字（と時刻のコロン）を全角にする。"""
    if not fullwidth:
        return text
    text = text.translate(_FULLWIDTH)
    return text.replace(":", "：") if colon else text


@st.composite
def date_renderings(draw, dt: datetime) -> tuple[str, bool]:
    """日付の表記を作る。戻り値は（文字列, 年を含むか）。"""
    style = draw(st.sampled_from(["ymd", "md", "slash_md", "iso", "iso_slash"]))
    pad = draw(st.booleans())
    fullwidth = draw(st.booleans())
    m = f"{dt.month:02d}" if pad else str(dt.month)
    d = f"{dt.day:02d}" if pad else str(dt.day)
    if style == "ymd":
        text, has_year = f"{dt.year}年{m}月{d}日", True
    elif style == "md":
        text, has_year = f"{m}月{d}日", False
    elif style == "slash_md":
        text, has_year = f"{dt.month}/{dt.day}", False
    elif style == "iso":
        text, has_year = f"{dt.year}-{dt.month:02d}-{dt.day:02d}", True
    else:
        text, has_year = f"{dt.year}/{dt.month}/{dt.day}", True
    return _fw(text, fullwidth), has_year


@st.composite
def time_renderings(draw, dt: datetime) -> str:
    """同じ時刻を表すさまざまな表記（24 時間制、午前・午後、分の省略）を作る。"""
    h, mi = dt.hour, dt.minute
    style = draw(st.sampled_from(["colon", "kanji", "omit", "ap_colon", "ap_kanji"]))
    if style == "omit" and mi != 0:
        style = "kanji"
    fullwidth = draw(st.booleans())
    h12 = h % 12 or 12
    ap = "午前" if h < 12 else "午後"
    sp = draw(st.sampled_from(["", " "]))
    if style == "colon":
        text = f"{h}:{mi:02d}"
    elif style == "kanji":
        text = f"{h}時{mi}分" if draw(st.booleans()) or mi else f"{h}時{mi:02d}分"
    elif style == "omit":
        text = f"{h}時"
    elif style == "ap_colon":
        text = f"{ap}{sp}{h12}:{mi:02d}"
    else:
        text = f"{ap}{sp}{h12}時" if mi == 0 and draw(st.booleans()) else f"{ap}{sp}{h12}時{mi}分"
    return _fw(text, fullwidth, colon=True)


_HOSTS = st.from_regex(r"[a-z]{1,8}(\.[a-z]{1,8}){0,2}\.(com|jp|org)", fullmatch=True)
_PATH_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-_."


@st.composite
def url_parts(draw) -> tuple[str, str, str]:
    """URL を（スキーム, ホスト名, パス以降）に分けて作る。パス以降は必ず「/」で始まる。"""
    scheme = draw(st.sampled_from(["http", "https"]))
    host = draw(_HOSTS)
    path = "/" + draw(st.text(_PATH_CHARS + "/", max_size=12))
    if draw(st.booleans()):
        path += "?" + draw(st.text(_PATH_CHARS + "=&", min_size=1, max_size=8))
    if draw(st.booleans()):
        path += "#" + draw(st.text(_PATH_CHARS, min_size=1, max_size=6))
    return scheme, host, path


def _mix_case(draw, text: str) -> str:
    """英字ごとに大文字・小文字をランダムに選ぶ。"""
    return "".join(c.upper() if draw(st.booleans()) else c for c in text)


@st.composite
def case_variant_urls(draw, parts: tuple[str, str, str]) -> str:
    """スキームとホスト名の大文字小文字だけを変えた URL を作る。"""
    scheme, host, tail = parts
    return f"{_mix_case(draw, scheme)}://{_mix_case(draw, host)}{tail}"


@st.composite
def mutated_tails(draw, tail: str) -> str:
    """パス以降を 1 文字だけ変える（末尾に追加、または 1 文字の置換）。"""
    if draw(st.booleans()):
        return tail + draw(st.sampled_from(list("abcxyz0189")))
    idx = draw(st.integers(1, len(tail) - 1)) if len(tail) > 1 else 0
    if idx == 0:
        return tail + "z"
    old = tail[idx]
    new = draw(st.sampled_from([c for c in _PATH_CHARS if c != old]))
    return tail[:idx] + new + tail[idx + 1 :]


@st.composite
def separators(draw) -> str:
    """本文の部品どうしをつなぐ区切り（URL の直後に日本語の句点などが来る形を含む）。"""
    return draw(st.sampled_from(["。", " ", "、", "。\n", "。 "]))


def _join(draw, pieces: list[str]) -> str:
    out = ""
    for p in pieces:
        out += p + draw(separators())
    return out


@st.composite
def event_and_matching_body(draw):
    """開始日時（と任意の URL）を持つ Event_Info と、同じ値を別表記で書いた本文を作る。"""
    start = draw(start_datetimes())
    use_url = draw(st.booleans())
    parts = draw(url_parts()) if use_url else None
    event = EventInfo(
        start_at=start,
        url=f"{parts[0]}://{parts[1]}{parts[2]}" if parts else None,
    )
    date_text, _ = draw(date_renderings(start))
    time_text = draw(time_renderings(start))
    # 日付・時刻のどちらか、または両方を書く
    chosen = draw(st.sampled_from([("d",), ("t",), ("d", "t")]))
    pieces = [draw(st.sampled_from(_FILLERS))]
    if "d" in chosen:
        pieces.append(date_text)
    if "t" in chosen:
        pieces.append(time_text)
    if parts:
        pieces.append(draw(case_variant_urls(parts)))
    pieces.append(draw(st.sampled_from(_FILLERS)))
    return event, _join(draw, pieces)


# ---------------------------------------------------------------------------
# (a) 一致する表記は不一致警告も記載漏れ警告も出さない
# ---------------------------------------------------------------------------


@given(data=st.data())
def test_property4_matching_notations_yield_no_warnings(data) -> None:
    """Property 4(a)(b): 同じ日時・URL を別表記で書いても警告は出ない。

    年を省いた月日、午前・午後を 24 時間制に直した時刻、分の省略（0 分）、全角数字を含む。

    **Validates: Requirements 12.2, 12.3, 12.8, 12.9**
    """
    event, body = data.draw(event_and_matching_body())
    assert find_consistency_warnings(body, event) == []


# ---------------------------------------------------------------------------
# (b) 日付が違えば不一致
# ---------------------------------------------------------------------------


@given(
    start=start_datetimes(),
    shift=st.integers(1, 30).flatmap(lambda n: st.sampled_from([n, -n])),
    data=st.data(),
)
def test_property4_different_day_is_mismatch(start, shift, data) -> None:
    """Property 4(b): 本文の日付が Event_Info の日付と 1 日でも違えば不一致が出る。

    **Validates: Requirements 12.3, 12.8**
    """
    other = start + timedelta(days=shift)
    date_text, _ = data.draw(date_renderings(other))
    body = f"案内です。{date_text}に開催します。"
    warnings = find_consistency_warnings(body, EventInfo(start_at=start))
    mismatches = [
        w
        for w in warnings
        if w.kind is ConsistencyKind.MISMATCH and w.value_type is ConsistencyValueType.DATE
    ]
    assert [w.matched_text for w in mismatches] == [date_text]


@given(start=start_datetimes(), year_shift=st.sampled_from([-1, 1, 2]), fullwidth=st.booleans())
def test_property4_different_year_is_mismatch(start, year_shift, fullwidth) -> None:
    """Property 4(b): 年が両方に書いてあり、年だけが違う日付は不一致になる。

    **Validates: Requirements 12.3, 12.8**
    """
    date_text = _fw(f"{start.year + year_shift}年{start.month}月{start.day}日", fullwidth)
    warnings = find_consistency_warnings(f"案内です。{date_text}です。", EventInfo(start_at=start))
    assert any(
        w.kind is ConsistencyKind.MISMATCH
        and w.value_type is ConsistencyValueType.DATE
        and w.matched_text == date_text
        for w in warnings
    )


# ---------------------------------------------------------------------------
# (c) URL
# ---------------------------------------------------------------------------


@given(parts=url_parts(), data=st.data())
def test_property4_url_case_difference_in_scheme_and_host_matches(parts, data) -> None:
    """Property 4(c): スキームとホスト名の大文字小文字だけが違う URL は一致する。

    **Validates: Requirements 12.3, 12.9**
    """
    event = EventInfo(url=f"{parts[0]}://{parts[1]}{parts[2]}")
    body_url = data.draw(case_variant_urls(parts))
    assert find_consistency_warnings(f"詳細は{body_url}。", event) == []


@given(parts=url_parts(), data=st.data())
def test_property4_url_tail_difference_is_mismatch(parts, data) -> None:
    """Property 4(c): パス・クエリ・フラグメントが 1 文字でも違えば不一致になる。

    **Validates: Requirements 12.3, 12.9**
    """
    scheme, host, tail = parts
    event = EventInfo(url=f"{scheme}://{host}{tail}")
    new_tail = data.draw(mutated_tails(tail))
    assert new_tail != tail
    body_url = data.draw(case_variant_urls((scheme, host, new_tail)))
    warnings = find_consistency_warnings(f"詳細は{body_url}。", event)
    url_mismatches = [
        w
        for w in warnings
        if w.kind is ConsistencyKind.MISMATCH and w.value_type is ConsistencyValueType.URL
    ]
    assert [w.matched_text for w in url_mismatches] == [body_url]


# ---------------------------------------------------------------------------
# (d) 同種の値が Event_Info になければ不一致を出さない
# ---------------------------------------------------------------------------


@given(start=start_datetimes(), parts=url_parts(), data=st.data())
def test_property4_no_same_kind_in_event_means_no_mismatch(start, parts, data) -> None:
    """Property 4(d): Event_Info に同種の値がなければ、その種類の不一致は出ない。

    **Validates: Requirements 12.3**
    """
    url = f"{parts[0]}://{parts[1]}{parts[2]}"
    other = start + timedelta(days=data.draw(st.integers(1, 30)))
    date_text, _ = data.draw(date_renderings(other))
    time_text = data.draw(time_renderings(other))
    body = f"案内です。{date_text} {time_text}。{url}。"

    # 値を何も持たない Event_Info: 警告は一切出ない
    assert find_consistency_warnings(body, EventInfo()) == []

    # URL だけを持つ: 日付・時刻の不一致は出ない
    only_url = find_consistency_warnings(body, EventInfo(url=url))
    assert all(w.kind is not ConsistencyKind.MISMATCH for w in only_url)

    # 開始日時だけを持つ: URL の不一致は出ない
    only_start = find_consistency_warnings(body, EventInfo(start_at=start))
    assert all(w.value_type is not ConsistencyValueType.URL for w in only_start)


# ---------------------------------------------------------------------------
# (e) 記載漏れ
# ---------------------------------------------------------------------------


@given(
    start=start_datetimes(),
    parts=url_parts(),
    with_start=st.booleans(),
    with_url=st.booleans(),
    data=st.data(),
)
def test_property4_missing_items_are_reported_once_each(
    start, parts, with_start, with_url, data
) -> None:
    """Property 4(e): 本文に開始日時または URL がなければ、項目ごとに記載漏れが 1 件出る。

    **Validates: Requirements 12.4**
    """
    url = f"{parts[0]}://{parts[1]}{parts[2]}"
    event = EventInfo(start_at=start, url=url)
    pieces = ["案内です"]
    if with_start:
        pieces.append(data.draw(date_renderings(start))[0])
    if with_url:
        pieces.append(data.draw(case_variant_urls(parts)))
    body = "。".join(pieces) + "。"

    warnings = find_consistency_warnings(body, event)
    assert all(w.kind is ConsistencyKind.MISSING for w in warnings)
    expected = []
    if not with_start:
        expected.append("starts_at")
    if not with_url:
        expected.append("url")
    assert [w.event_field for w in warnings] == expected
    for w in warnings:
        assert len(w.event_values) == 1
        assert (w.value_type, w.matched_text, w.start, w.end) == (None, None, None, None)


# ---------------------------------------------------------------------------
# (f) event_info が None のとき警告は空
# ---------------------------------------------------------------------------


@given(body=st.text(max_size=200), data=st.data())
def test_property4_none_event_info_yields_no_warnings(body, data) -> None:
    """Property 4(f): event_info が None なら、どんな本文でも警告は空（要件 12.10）。

    **Validates: Requirements 12.2, 12.4**
    """
    dt = data.draw(start_datetimes())
    full = f"{body} {data.draw(date_renderings(dt))[0]} {data.draw(time_renderings(dt))} https://Example.com/x"
    assert find_consistency_warnings(full, None) == []
    assert find_consistency_warnings(body, None) == []


# ---------------------------------------------------------------------------
# (g) 警告の中身
# ---------------------------------------------------------------------------


@st.composite
def arbitrary_event_and_body(draw):
    """開始日時・終了日時・URL・追加項目をランダムに持つ Event_Info と、雑多な本文を作る。"""
    start = draw(st.none() | start_datetimes())
    end = draw(st.none() | start_datetimes())
    url = None
    if draw(st.booleans()):
        p = draw(url_parts())
        url = f"{p[0]}://{p[1]}{p[2]}"
    extras = []
    for i in range(draw(st.integers(0, 2))):
        ex = draw(start_datetimes())
        extras.append((f"追加{i}", f"{draw(date_renderings(ex))[0]} {draw(time_renderings(ex))}"))
    event = EventInfo(start_at=start, end_at=end, url=url, extra_items=tuple(extras))

    pieces: list[str] = []
    for _ in range(draw(st.integers(0, 6))):
        kind = draw(st.sampled_from(["filler", "date", "time", "url", "event_url"]))
        if kind == "filler":
            pieces.append(draw(st.sampled_from(_FILLERS)))
        elif kind == "date":
            pieces.append(draw(date_renderings(draw(start_datetimes())))[0])
        elif kind == "time":
            pieces.append(draw(time_renderings(draw(start_datetimes()))))
        elif kind == "url":
            p = draw(url_parts())
            pieces.append(draw(case_variant_urls(p)))
        elif url is not None:
            pieces.append(url)
    return event, _join(draw, pieces)


@given(pair=arbitrary_event_and_body(), target=st.sampled_from(list(ConsistencyTarget)))
def test_property4_warning_contents(pair, target) -> None:
    """Property 4(g): 警告の中身が要件 12.5 を満たす。

    不一致は値の種類・該当文字列・コードポイント単位の位置を持ち、``body[start:end]`` が
    該当文字列に等しい。すべての警告が種別・対象・Event_Info 側の項目名と値を持つ。

    **Validates: Requirements 12.5**
    """
    event, body = pair
    for w in find_consistency_warnings(body, event, target=target):
        assert w.kind in (ConsistencyKind.MISMATCH, ConsistencyKind.MISSING)
        assert w.target is target
        assert w.event_field
        assert len(w.event_values) >= 1
        if w.kind is ConsistencyKind.MISMATCH:
            assert w.value_type is not None
            assert w.matched_text
            assert w.start is not None and w.end is not None
            assert 0 <= w.start < w.end <= len(body)
            assert body[w.start : w.end] == w.matched_text
        else:
            assert w.event_field in ("starts_at", "url")
            assert len(w.event_values) == 1


# ---------------------------------------------------------------------------
# (h) 決定性と非破壊
# ---------------------------------------------------------------------------


@given(pair=arbitrary_event_and_body())
def test_property4_deterministic_and_non_destructive(pair) -> None:
    """Property 4(h): 同じ入力なら結果が同じで、本文も Event_Info も変更しない。

    **Validates: Requirements 12.2, 12.3, 12.4**
    """
    event, body = pair
    event_before = copy.deepcopy(event)
    body_before = str(body)
    first = find_consistency_warnings(body, event)
    second = find_consistency_warnings(body, event)
    assert first == second
    assert event == event_before
    assert body == body_before
