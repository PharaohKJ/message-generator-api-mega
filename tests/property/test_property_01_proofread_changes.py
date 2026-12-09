"""Property 1: 校正の変更一覧の適用は校正後の本文に一致する。

Validates: Requirements 5.3, 5.5, 5.6, 5.9
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from message_api.domain.enums import ChangeKind
from message_api.domain.models import Change
from message_api.domain.proofread import (
    InvalidChangesError,
    apply_changes,
    build_changes,
    validate_changes,
)

# 絵文字、結合文字、補助面の文字、全角、改行を含む本文の文字集合
_SPECIAL = st.sampled_from(
    ["😀", "👨‍👩‍👧", "é", "が", "𠮷", "𝒳", "あ", "漢", "Ａ", "　", "\n", "\r\n", "a", " "]
)
_CHAR = st.one_of(_SPECIAL, st.characters(blacklist_categories=("Cs",)))


def _text(min_size: int, max_size: int) -> st.SearchStrategy[str]:
    """複数コードポイントの要素を含む文字列を、コードポイント数の上限で切って作る。"""
    return (
        st.lists(_CHAR, min_size=min_size, max_size=max_size)
        .map(lambda items: "".join(items)[:max_size])
        .filter(lambda text: len(text) >= min_size)
    )


_draft = _text(1, 5000)
# 往復の検証は差分計算が重いので短めの本文を使う
_short_draft = _text(0, 200)
_after = _text(0, 50)
_reason = st.text(st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=200)


@st.composite
def _draft_and_changes(draw: st.DrawFn) -> tuple[str, list[Change]]:
    """本文と、重ならず開始位置の昇順に並ぶ変更の一覧を作る。"""
    draft = draw(_draft)
    n = len(draft)
    count = draw(st.integers(min_value=0, max_value=8))
    points = sorted(draw(st.lists(st.integers(0, n), min_size=2 * count, max_size=2 * count)))
    changes: list[Change] = []
    for i in range(count):
        start, end = points[2 * i], points[2 * i + 1]
        changes.append(
            Change(
                before=draft[start:end],
                after=draw(_after),
                start=start,
                end=end,
                kind=draw(st.sampled_from(list(ChangeKind))),
                reason=draw(_reason),
            )
        )
    return draft, changes


def _reference_apply(draft: str, changes: list[Change]) -> str:
    """参照実装: 変更を後ろから順にスライスで置き換える。"""
    result = draft
    for c in reversed(changes):
        result = result[: c.start] + c.after + result[c.end :]
    return result


@given(_draft_and_changes())
def test_apply_matches_reference_and_validates(data: tuple[str, list[Change]]) -> None:
    """Property 1: 適用結果は参照実装と一致し、検証が通る。

    Validates: Requirements 5.3, 5.5, 5.6, 5.9
    """
    draft, changes = data
    body = apply_changes(draft, changes)
    assert body == _reference_apply(draft, changes)
    validate_changes(draft, changes, body)


@given(_draft_and_changes())
def test_changes_are_ordered_and_match_before(data: tuple[str, list[Change]]) -> None:
    """Property 1: 各変更の before は該当範囲に一致し、範囲は重ならず昇順である。

    Validates: Requirements 5.3, 5.5, 5.6
    """
    draft, changes = data
    previous_end = 0
    for c in changes:
        assert draft[c.start : c.end] == c.before
        assert previous_end <= c.start <= c.end <= len(draft)
        previous_end = c.end


@given(_draft)
def test_empty_changes_is_identity(draft: str) -> None:
    """Property 1: 変更が空なら本文は変わらない。

    Validates: Requirements 5.9
    """
    assert apply_changes(draft, []) == draft
    validate_changes(draft, [], draft)


@given(_short_draft, _short_draft)
def test_build_changes_round_trip(draft: str, body: str) -> None:
    """Property 1: build_changes の結果を適用すると校正後の本文に戻る。

    Validates: Requirements 5.3, 5.5, 5.6, 5.9
    """
    changes = build_changes(draft, body)
    assert apply_changes(draft, changes) == body
    validate_changes(draft, changes, body)


@given(_draft_and_changes(), st.data())
def test_out_of_range_is_rejected(data: tuple[str, list[Change]], draw: st.DataObject) -> None:
    """Property 1: 範囲外の位置を 1 か所入れると検証が失敗する。

    Validates: Requirements 5.5
    """
    draft, changes = data
    assume(changes)
    i = draw.draw(st.integers(0, len(changes) - 1))
    broken = list(changes)
    broken[i] = replace(changes[i], end=len(draft) + 1)
    with pytest.raises(InvalidChangesError):
        validate_changes(draft, broken)


@given(_draft_and_changes(), st.data())
def test_before_mismatch_is_rejected(data: tuple[str, list[Change]], draw: st.DataObject) -> None:
    """Property 1: before が本文と一致しない変更があると検証が失敗する。

    Validates: Requirements 5.5
    """
    draft, changes = data
    assume(changes)
    i = draw.draw(st.integers(0, len(changes) - 1))
    broken = list(changes)
    broken[i] = replace(changes[i], before=changes[i].before + "x")
    with pytest.raises(InvalidChangesError):
        validate_changes(draft, broken)


@given(_draft_and_changes(), st.data())
def test_overlap_is_rejected(data: tuple[str, list[Change]], draw: st.DataObject) -> None:
    """Property 1: 範囲が重なる変更を 1 件足すと検証が失敗する。

    Validates: Requirements 5.3, 5.6
    """
    draft, changes = data
    candidates = [i for i, c in enumerate(changes) if c.end > c.start]
    assume(candidates)
    i = draw.draw(st.sampled_from(candidates))
    base = changes[i]
    # 直前の変更の範囲の内側（end - 1）に始まる挿入を直後に置く
    position = draw.draw(st.integers(base.start, base.end - 1))
    overlapping = replace(base, before="", after="y", start=position, end=position)
    broken = [*changes[: i + 1], overlapping, *changes[i + 1 :]]
    with pytest.raises(InvalidChangesError):
        validate_changes(draft, broken)


@given(_draft_and_changes(), st.data())
def test_order_violation_is_rejected(data: tuple[str, list[Change]], draw: st.DataObject) -> None:
    """Property 1: 隣り合う 2 件を入れ替えて昇順を崩すと検証が失敗する。

    Validates: Requirements 5.3, 5.6
    """
    draft, changes = data
    # 入れ替えて実際に昇順が崩れる隣接ペアだけを対象にする
    pairs = [i for i in range(len(changes) - 1) if changes[i].start < changes[i + 1].end]
    assume(pairs)
    i = draw.draw(st.sampled_from(pairs))
    broken = list(changes)
    broken[i], broken[i + 1] = broken[i + 1], broken[i]
    with pytest.raises(InvalidChangesError):
        validate_changes(draft, broken)
