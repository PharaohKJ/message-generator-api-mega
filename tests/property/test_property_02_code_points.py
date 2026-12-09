"""Property 2: 文字数と入力長はコードポイントで数える

**Validates: Requirements 7.4, 14.10**

文字数と入力長の判定は、バイト数・UTF-16 のコードユニット数・書記素ではなく、
Unicode コードポイント数で行う。Hypothesis の設定は tests/conftest.py のプロファイルに従う。
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from message_api.api.validation import DRAFT_MESSAGE_MAX
from message_api.domain.counting import (
    COUNT_METHOD_CODE_POINTS,
    FIXED_URL_LENGTH,
    URL_COUNT_METHOD_ACTUAL,
    URL_COUNT_METHOD_FIXED_23,
    count_code_points,
    count_text_length,
)
from message_api.domain.models import PlatformProfile

# 孤立サロゲート（カテゴリ Cs）は除外する
_NO_SURROGATE = st.characters(exclude_categories=("Cs",))

# 補助面（U+10000 以上）の文字。UTF-16 ではサロゲートペア（2 コードユニット）になる
_ASTRAL_CHAR = st.characters(
    min_codepoint=0x10000, max_codepoint=0x10FFFF, exclude_categories=("Cs",)
)

# 結合文字、ZWJ、異体字選択子、国旗の地域指示記号、肌色修飾子など
_SPECIAL_CHAR = st.sampled_from(
    [
        "\u0301",  # 結合アクセント
        "\u3099",  # 結合濁点
        "\u200d",  # ZWJ
        "\ufe0f",  # 異体字選択子 16
        "\U0001f1ef",  # 地域指示記号 J
        "\U0001f1f5",  # 地域指示記号 P
        "\U0001f3fb",  # 肌色修飾子
        "\U0001f468",  # 👨
        "\U0001f469",  # 👩
        "\U0001f600",  # 😀
        "\u3042",  # あ
        "\uff21",  # 全角 A
        "\x00",
        "\x07",
        "\x1b",
        "\x7f",
        "\u0085",
        "\n",
        "\r\n",
    ]
)

# 絵文字・結合文字・ZWJ 列・制御文字・全角を意図的に含む文字列
mixed_text = st.lists(
    st.one_of(_NO_SURROGATE, _ASTRAL_CHAR, _SPECIAL_CHAR),
    max_size=60,
).map("".join)

# 一般の文字列（孤立サロゲートを含まない）
any_text = st.one_of(st.text(alphabet=_NO_SURROGATE, max_size=200), mixed_text)

# 補助面の文字を 1 文字以上含む文字列
astral_text = st.tuples(
    mixed_text,
    st.lists(_ASTRAL_CHAR, min_size=1, max_size=20).map("".join),
    mixed_text,
).map("".join)

# 空白・改行・ASCII 以外の文字だけで作る URL 以外の部分（URL の判定に影響しない）
_NON_URL_CHAR = st.one_of(_NO_SURROGATE, _ASTRAL_CHAR, _SPECIAL_CHAR).filter(
    lambda ch: not ("\x21" <= ch <= "\x7e")
)
non_url_part = st.lists(_NON_URL_CHAR, max_size=20).map("".join)
non_empty_non_url_part = st.lists(_NON_URL_CHAR, min_size=1, max_size=20).map("".join)

# URL: http(s):// と、ASCII の可視文字だけの末尾
url_text = st.builds(
    lambda scheme, tail: f"{scheme}://{tail}",
    st.sampled_from(["http", "https", "HTTP", "Https"]),
    st.text(alphabet=st.characters(min_codepoint=0x21, max_codepoint=0x7E), max_size=40),
)


@st.composite
def body_with_urls(draw):
    """URL を 0 件以上含む本文を作る。(本文, URL 以外の部分の連結, URL の件数) を返す。

    URL 同士が隣り合って 1 件に結合しないよう、URL の間の部分は 1 文字以上にする。
    """
    count = draw(st.integers(min_value=0, max_value=4))
    urls = [draw(url_text) for _ in range(count)]
    if count == 0:
        part = draw(non_url_part)
        return part, part, 0
    parts = [draw(non_url_part)]
    parts += [draw(non_empty_non_url_part) for _ in range(count - 1)]
    parts.append(draw(non_url_part))
    body = parts[0]
    for url, part in zip(urls, parts[1:], strict=True):
        body += url + part
    return body, "".join(parts), count


def _profile(url_count_method: str) -> PlatformProfile:
    return PlatformProfile(
        max_length=280,
        count_method=COUNT_METHOD_CODE_POINTS,
        max_hashtags=3,
        url_count_method=url_count_method,
    )


@given(any_text)
def test_count_code_points_equals_len(s: str) -> None:
    """Property 2 / Validates: Requirements 7.4, 14.10

    任意の文字列で count_code_points(s) は len(s) に一致する。
    """
    assert count_code_points(s) == len(s)
    # 結合文字や ZWJ 列があっても、書記素ではなくコードポイントで数える
    assert count_code_points(s) == len(list(s))


@given(any_text, any_text)
def test_count_code_points_is_additive_over_concatenation(a: str, b: str) -> None:
    """Property 2 / Validates: Requirements 7.4, 14.10

    連結の加法性: count_code_points(a + b) == count_code_points(a) + count_code_points(b)。
    """
    assert count_code_points(a + b) == count_code_points(a) + count_code_points(b)


@given(astral_text)
def test_count_code_points_differs_from_utf16_and_utf8_length(s: str) -> None:
    """Property 2 / Validates: Requirements 7.4, 14.10

    補助面の文字を含むと、コードポイント数は UTF-16 のコードユニット数より小さく、
    UTF-8 のバイト数よりも小さい。
    """
    utf16_units = len(s.encode("utf-16-le")) // 2
    astral_count = sum(1 for ch in s if ord(ch) > 0xFFFF)
    assert astral_count >= 1
    assert count_code_points(s) < utf16_units
    assert utf16_units == count_code_points(s) + astral_count
    assert count_code_points(s) < len(s.encode("utf-8"))


@given(body_with_urls().filter(lambda t: t[2] == 0))
def test_count_text_length_without_url_matches_count_code_points(
    data: tuple[str, str, int],
) -> None:
    """Property 2 / Validates: Requirements 7.4

    本文に URL を含まないとき、code_points の数え方は url_count_method によらず
    count_code_points に一致する。
    """
    body, _, _ = data
    for method in (URL_COUNT_METHOD_ACTUAL, URL_COUNT_METHOD_FIXED_23):
        assert count_text_length(body, _profile(method)) == count_code_points(body)


@given(body_with_urls())
def test_count_text_length_fixed_23_counts_each_url_as_23(
    data: tuple[str, str, int],
) -> None:
    """Property 2 / Validates: Requirements 7.4

    fixed_23 では、URL 以外の部分の文字数 + 23 × URL の件数に一致する。
    """
    body, non_url, url_count = data
    expected = count_code_points(non_url) + FIXED_URL_LENGTH * url_count
    assert count_text_length(body, _profile(URL_COUNT_METHOD_FIXED_23)) == expected


@given(body_with_urls())
def test_count_text_length_actual_counts_whole_body(
    data: tuple[str, str, int],
) -> None:
    """Property 2 / Validates: Requirements 7.4

    actual では、URL を含めた本文全体を本文の数え方で数えた値に一致する。
    """
    body, _, _ = data
    assert count_text_length(body, _profile(URL_COUNT_METHOD_ACTUAL)) == count_code_points(body)


@given(st.lists(_ASTRAL_CHAR, min_size=1, max_size=5).map("".join))
def test_length_limit_uses_code_points_not_bytes(unit: str) -> None:
    """Property 2 / Validates: Requirements 14.10

    入力長の上限（draft_message は 5,000）の判定は、バイト数や UTF-16 の長さではなく
    コードポイント数で行う。ちょうど上限のコードポイント数は以内、1 つ多いと超過になる。
    """
    at_limit = (unit * (DRAFT_MESSAGE_MAX // len(unit) + 1))[:DRAFT_MESSAGE_MAX]
    over_limit = at_limit + unit[0]

    assert count_code_points(at_limit) == DRAFT_MESSAGE_MAX
    assert count_code_points(at_limit) <= DRAFT_MESSAGE_MAX
    assert count_code_points(over_limit) == DRAFT_MESSAGE_MAX + 1
    assert count_code_points(over_limit) > DRAFT_MESSAGE_MAX
    # バイト数や UTF-16 の長さで判定すると、上限以内の文字列が超過と誤判定される
    assert len(at_limit.encode("utf-8")) > DRAFT_MESSAGE_MAX
    assert len(at_limit.encode("utf-16-le")) // 2 > DRAFT_MESSAGE_MAX
