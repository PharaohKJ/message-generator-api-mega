"""Property 16: Tag の正規化は冪等で、検索はモデル（Python の集合の積）と一致する
この段階では正規化の部分だけを確かめる（検索の部分は ProjectRepository の実装後に足す）。
**Validates: Requirements 6.1, 6.2**
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from message_api.domain.tags import InvalidTagError, normalize_tag, normalize_tags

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
