"""Tag の正規化と検証（domain/tags.py）のユニットテスト。"""

from __future__ import annotations

import pytest

from message_api.domain.tags import (
    InvalidTagError,
    normalize_search_tags,
    normalize_tag,
    normalize_tags,
)


def test_前後の空白と先頭のシャープを除き小文字にする() -> None:
    assert normalize_tag(" #Music ") == "music"
    assert normalize_tag("music") == "music"


def test_全角は_nfkc_で半角になる() -> None:
    assert normalize_tag("＃ＭＵＳＩＣ１") == "music1"


@pytest.mark.parametrize("value", ["", "   ", "#", "a#b", "##a", "x" * 51, "a\x00b", "a\nb"])
def test_不正な_tag_は_invalid_tag_error(value: str) -> None:
    with pytest.raises(InvalidTagError):
        normalize_tag(value)


def test_50_文字は通り_51_文字は通らない() -> None:
    assert normalize_tag("あ" * 50) == "あ" * 50
    with pytest.raises(InvalidTagError):
        normalize_tag("あ" * 51)


def test_正規化の後で同じになる_tag_は_1_つにまとめて昇順にする() -> None:
    assert normalize_tags([" #Music ", "music", "Art", "b"]) == ("art", "b", "music")


def test_20_個は通り_21_個は通らない() -> None:
    assert len(normalize_tags([f"t{i}" for i in range(20)])) == 20
    with pytest.raises(InvalidTagError):
        normalize_tags([f"t{i}" for i in range(21)])


def test_個数は重複を除いてから数える() -> None:
    values = [f"t{i}" for i in range(20)] + ["T0", "#t1"]
    assert len(normalize_tags(values)) == 20


def test_検索の_tag_は_5_個まで() -> None:
    assert len(normalize_search_tags(["a", "b", "c", "d", "e"])) == 5
    with pytest.raises(InvalidTagError):
        normalize_search_tags(["a", "b", "c", "d", "e", "f"])


def test_検索の_tag_が_0_個でも通る() -> None:
    assert normalize_search_tags([]) == ()
