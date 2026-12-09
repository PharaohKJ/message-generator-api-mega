"""校正の変更一覧の適用と検証の単体テスト。"""

from __future__ import annotations

import pytest

from message_api.domain.enums import ChangeKind
from message_api.domain.models import Change
from message_api.domain.proofread import (
    InvalidChangesError,
    apply_changes,
    build_changes,
    validate_changes,
)


def _c(
    before: str,
    after: str,
    start: int,
    end: int,
    reason: str = "理由",
    kind: ChangeKind = ChangeKind.TYPO,
) -> Change:
    return Change(before=before, after=after, start=start, end=end, kind=kind, reason=reason)


def test_空の変更一覧は本文をそのまま返す() -> None:
    assert apply_changes("こんにちは", []) == "こんにちは"
    validate_changes("こんにちは", [], "こんにちは")


def test_単一の置換を適用する() -> None:
    draft = "今日はいい点気です"
    changes = [_c("点", "天", 5, 6)]
    assert apply_changes(draft, changes) == "今日はいい天気です"
    validate_changes(draft, changes, "今日はいい天気です")


def test_複数の変更を適用する() -> None:
    draft = "abcdef"
    changes = [_c("a", "A", 0, 1), _c("cd", "X", 2, 4), _c("f", "FF", 5, 6)]
    assert apply_changes(draft, changes) == "AbXeFF"
    validate_changes(draft, changes, "AbXeFF")


def test_挿入と削除() -> None:
    draft = "abc"
    insert = _c("", "XY", 1, 1)
    delete = _c("c", "", 2, 3)
    assert apply_changes(draft, [insert, delete]) == "aXYb"
    validate_changes(draft, [insert, delete], "aXYb")


def test_絵文字を含む本文はコードポイント単位で扱う() -> None:
    draft = "A😀B👨‍👩‍👧C"
    changes = [_c("😀", "🙂", 1, 2), _c("C", "D", len(draft) - 1, len(draft))]
    assert apply_changes(draft, changes) == "A🙂B👨‍👩‍👧D"
    validate_changes(draft, changes)


def test_隣接する範囲は重ならない() -> None:
    draft = "abcd"
    changes = [_c("ab", "X", 0, 2), _c("cd", "Y", 2, 4)]
    validate_changes(draft, changes, "XY")


@pytest.mark.parametrize(
    "change",
    [
        _c("a", "b", -1, 0),
        _c("", "x", 4, 4),
        _c("abc", "x", 2, 5),
        _c("b", "x", 2, 1),
    ],
)
def test_位置が範囲外なら失敗する(change: Change) -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abc", [change])


def test_before_が一致しなければ失敗する() -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abc", [_c("x", "y", 0, 1)])


def test_範囲が重なれば失敗する() -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abcd", [_c("abc", "X", 0, 3), _c("cd", "Y", 2, 4)])


def test_開始位置の昇順でなければ失敗する() -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abcd", [_c("c", "X", 2, 3), _c("a", "Y", 0, 1)])


def test_proofread_body_が一致しなければ失敗する() -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abc", [_c("a", "X", 0, 1)], "Yb c")


@pytest.mark.parametrize("reason", ["", "あ" * 201])
def test_理由の長さ違反は失敗する(reason: str) -> None:
    with pytest.raises(InvalidChangesError):
        validate_changes("abc", [_c("a", "X", 0, 1, reason=reason)])


def test_理由の長さの境界は許される() -> None:
    validate_changes("abc", [_c("a", "X", 0, 1, reason="あ")])
    validate_changes("abc", [_c("a", "X", 0, 1, reason="あ" * 200)])


def test_例外は_ValueError_の派生である() -> None:
    assert issubclass(InvalidChangesError, ValueError)


def test_build_changes_は検証を通り校正後の本文を再現する() -> None:
    draft = "今日は😀いい点気です。よろしく"
    body = "今日はいい天気です。よろしくお願いします"
    changes = build_changes(draft, body)
    assert changes
    validate_changes(draft, changes, body)
    assert apply_changes(draft, changes) == body


def test_build_changes_は同一なら空を返す() -> None:
    assert build_changes("abc", "abc") == []
