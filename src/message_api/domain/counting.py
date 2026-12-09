"""文字数の数え方（要件 7.4、14.10）。

Platform_Profile の ``count_method`` と ``url_count_method`` に入れる識別子の値と、
それぞれの数え方をここで定める。AWS にも I/O にも依存しない純粋な関数だけを置く。

本文の数え方（``count_method``）:
- ``code_points``: Unicode コードポイント数。
- ``weighted``: X 方式の重み付け。簡易版として、コードポイント U+0000〜U+10FF、
  U+2000〜U+200D、U+2010〜U+201F、U+2032〜U+2037 を 1、それ以外（全角、絵文字など）を 2 と数える。

URL の数え方（``url_count_method``）:
- ``actual``: URL の実際の長さを、本文の数え方（``count_method``）で数える。
- ``fixed_23``: URL 1 件を 23 文字と数える（X の短縮 URL の方式）。
"""

from __future__ import annotations

import re

from message_api.domain.models import PlatformProfile

# 本文の数え方の識別子
COUNT_METHOD_CODE_POINTS = "code_points"
COUNT_METHOD_WEIGHTED = "weighted"

# URL の数え方の識別子
URL_COUNT_METHOD_ACTUAL = "actual"
URL_COUNT_METHOD_FIXED_23 = "fixed_23"

SUPPORTED_COUNT_METHODS = (COUNT_METHOD_CODE_POINTS, COUNT_METHOD_WEIGHTED)
SUPPORTED_URL_COUNT_METHODS = (URL_COUNT_METHOD_ACTUAL, URL_COUNT_METHOD_FIXED_23)

# fixed_23 で URL 1 件を数える文字数
FIXED_URL_LENGTH = 23

# 重み 1 と数えるコードポイントの範囲（両端を含む）。これ以外は 2。
_WEIGHT_ONE_RANGES = (
    (0x0000, 0x10FF),
    (0x2000, 0x200D),
    (0x2010, 0x201F),
    (0x2032, 0x2037),
)

# URL: http:// または https:// で始まり、空白・改行・ASCII 以外の文字の直前で終わる（要件 12.2）。
_URL_PATTERN = re.compile(r"https?://[\x21-\x7e]*", re.IGNORECASE)


def count_code_points(text: str) -> int:
    """要件 14.10: 入力の文字数を Unicode コードポイントで数える。"""
    return len(text)


def _count_weighted(text: str) -> int:
    """重み付けの数え方で数える。重み 1 の範囲以外のコードポイントは 2 と数える。"""
    total = 0
    for ch in text:
        code = ord(ch)
        total += 1 if any(lo <= code <= hi for lo, hi in _WEIGHT_ONE_RANGES) else 2
    return total


def _count_by_method(text: str, count_method: str) -> int:
    """本文の数え方の識別子に従って数える。未知の識別子は ValueError。"""
    if count_method == COUNT_METHOD_CODE_POINTS:
        return count_code_points(text)
    if count_method == COUNT_METHOD_WEIGHTED:
        return _count_weighted(text)
    raise ValueError(f"未対応の count_method です: {count_method!r}")


def count_text_length(body: str, profile: PlatformProfile) -> int:
    """要件 7.4: Platform_Profile の数え方で文字数を数える。

    本文中の URL の部分は ``url_count_method`` で、それ以外の部分は ``count_method`` で数える。
    未知の識別子は、本文に URL がなくても ValueError とする。
    """
    if profile.count_method not in SUPPORTED_COUNT_METHODS:
        raise ValueError(f"未対応の count_method です: {profile.count_method!r}")
    if profile.url_count_method not in SUPPORTED_URL_COUNT_METHODS:
        raise ValueError(f"未対応の url_count_method です: {profile.url_count_method!r}")

    total = 0
    position = 0
    for match in _URL_PATTERN.finditer(body):
        total += _count_by_method(body[position : match.start()], profile.count_method)
        if profile.url_count_method == URL_COUNT_METHOD_FIXED_23:
            total += FIXED_URL_LENGTH
        else:
            total += _count_by_method(match.group(), profile.count_method)
        position = match.end()
    total += _count_by_method(body[position:], profile.count_method)
    return total
