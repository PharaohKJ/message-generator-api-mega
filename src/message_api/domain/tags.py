"""Tag の正規化と検証（純粋関数）。
保存と検索の両方で同じ関数を使い、表記ゆれ（全角半角、大文字小文字、先頭の ``#``）を吸収する。
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from message_api.domain.models import TAG_MAX_LENGTH, TAGS_PER_TARGET_MAX, TAGS_SEARCH_MAX


class InvalidTagError(ValueError):
    """Tag が規則に合わない。API 層が 400 invalid_request に変換する。"""


def normalize_tag(value: str) -> str:
    """Tag を正規化する。結果が規則に合わないときは InvalidTagError。
    手順は、NFKC、前後の空白の除去、先頭の ``#`` を 1 つ除去、小文字化。全角の ``＃`` も
    NFKC で ``#`` になるので同じに扱う。正規化後の値に対して、もう一度かけても変わらない。
    正規化後は 1〜50 文字で、``#`` と制御文字を含められない（索引のキーの区切りと衝突するため）。
    """
    text = unicodedata.normalize("NFKC", value).strip()
    if text.startswith("#"):
        text = text[1:]
    text = unicodedata.normalize("NFKC", text.lower()).strip()
    if not 1 <= len(text) <= TAG_MAX_LENGTH:
        raise InvalidTagError(f"Tag は 1 文字以上 {TAG_MAX_LENGTH} 文字以下にしてください。")
    if "#" in text:
        raise InvalidTagError("Tag に # を含めることはできません。")
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        raise InvalidTagError("Tag に制御文字を含めることはできません。")
    return text


def normalize_tags(values: Iterable[str]) -> tuple[str, ...]:
    """Tag の集まりを正規化し、重複を除いて昇順にする。20 個を超えたら InvalidTagError。
    個数は重複を除いた後で数える（``" #Music "`` と ``"music"`` は 1 つ）。
    """
    result = tuple(sorted({normalize_tag(value) for value in values}))
    if len(result) > TAGS_PER_TARGET_MAX:
        raise InvalidTagError(f"Tag は {TAGS_PER_TARGET_MAX} 個までです。")
    return result


def normalize_search_tags(values: Iterable[str]) -> tuple[str, ...]:
    """検索で指定する Tag を正規化し、重複を除いて昇順にする。5 個を超えたら InvalidTagError。"""
    result = tuple(sorted({normalize_tag(value) for value in values}))
    if len(result) > TAGS_SEARCH_MAX:
        raise InvalidTagError(f"検索で指定できる Tag は {TAGS_SEARCH_MAX} 個までです。")
    return result
