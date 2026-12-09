"""本文の重複判定（要件 3.7、11.3、11.4）。

比較は文字列の一致だけで行う。前後の空白（全角空白を含む Unicode の空白）は
除いて比べ、本文中の空白と大文字小文字は区別する。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence


def normalize_for_comparison(body: str) -> str:
    """比較用に前後の空白（全角空白を含む）を除く。本文中の空白は変えない。"""
    return body.strip()


def is_duplicate(body: str, prior_bodies: Iterable[str]) -> bool:
    """要件 11.3, 11.4: 前後の空白を除いて既出の案のどれかと同じかを判定する。"""
    target = normalize_for_comparison(body)
    return any(normalize_for_comparison(prior) == target for prior in prior_bodies)


def dedup_within(bodies: Sequence[str]) -> list[int]:
    """要件 3.7: 同じ Job の中で互いに異なる本文だけを残す添字を返す。

    前後の空白を除いて同じ本文は、先に出たものを残し、後のものを除く。
    """
    seen: set[str] = set()
    kept: list[int] = []
    for index, body in enumerate(bodies):
        key = normalize_for_comparison(body)
        if key in seen:
            continue
        seen.add(key)
        kept.append(index)
    return kept


def filter_new(bodies: Sequence[str], prior_bodies: Iterable[str]) -> tuple[list[int], list[int]]:
    """既出の案とも Job 内の先行する案とも重ならない本文の添字を分ける。

    要件 11.3〜11.5 の後処理で使う。
    戻り値は（残す添字, 除く添字）で、どちらも昇順。
    """
    seen = {normalize_for_comparison(prior) for prior in prior_bodies}
    kept: list[int] = []
    removed: list[int] = []
    for index, body in enumerate(bodies):
        key = normalize_for_comparison(body)
        if key in seen:
            removed.append(index)
            continue
        seen.add(key)
        kept.append(index)
    return kept, removed
