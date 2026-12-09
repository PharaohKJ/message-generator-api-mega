"""本文の重複判定の単体テスト（要件 3.7、11.3、11.4）。"""

from __future__ import annotations

from message_api.domain.dedup import (
    dedup_within,
    filter_new,
    is_duplicate,
    normalize_for_comparison,
)


def test_normalize_strips_ascii_and_fullwidth_spaces() -> None:
    assert normalize_for_comparison(" \t\n本文\u3000 ") == "本文"


def test_normalize_keeps_inner_spaces() -> None:
    assert normalize_for_comparison(" a b\u3000c ") == "a b\u3000c"


def test_is_duplicate_ignores_surrounding_whitespace() -> None:
    assert is_duplicate("  こんにちは\n", ["こんにちは"])
    assert is_duplicate("こんにちは", ["\u3000こんにちは\u3000"])


def test_is_duplicate_distinguishes_inner_whitespace() -> None:
    assert not is_duplicate("こん にちは", ["こんにちは"])


def test_is_duplicate_is_case_sensitive() -> None:
    assert not is_duplicate("Hello", ["hello"])


def test_is_duplicate_without_prior_bodies() -> None:
    assert not is_duplicate("本文", [])


def test_is_duplicate_accepts_iterator() -> None:
    assert is_duplicate("b", iter(["a", "b"]))


def test_dedup_within_keeps_first_and_order() -> None:
    bodies = ["A", " B ", "A ", "C", "B", "\u3000A"]
    assert dedup_within(bodies) == [0, 1, 3]


def test_dedup_within_all_distinct() -> None:
    assert dedup_within(["a", "a b", "A"]) == [0, 1, 2]


def test_filter_new_splits_kept_and_removed() -> None:
    bodies = ["既出", "新1", " 新1 ", "新2", "既出2"]
    kept, removed = filter_new(bodies, [" 既出 ", "既出2"])
    assert kept == [1, 3]
    assert removed == [0, 2, 4]


def test_filter_new_without_prior() -> None:
    assert filter_new(["a", "a ", "b"], []) == ([0, 2], [1])


def test_empty_inputs() -> None:
    assert dedup_within([]) == []
    assert filter_new([], ["a"]) == ([], [])
