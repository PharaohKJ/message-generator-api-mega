"""文字数の数え方の単体テスト（要件 7.4、14.10）。"""

from __future__ import annotations

import pytest

from message_api.domain.counting import count_code_points, count_text_length
from message_api.domain.models import PlatformProfile


def _profile(
    count_method: str = "code_points", url_count_method: str = "actual"
) -> PlatformProfile:
    return PlatformProfile(
        max_length=280,
        count_method=count_method,
        max_hashtags=5,
        url_count_method=url_count_method,
    )


class TestCountCodePoints:
    def test_ascii(self) -> None:
        assert count_code_points("abc") == 3

    def test_empty(self) -> None:
        assert count_code_points("") == 0

    def test_fullwidth_counts_one_each(self) -> None:
        assert count_code_points("こんにちは") == 5

    def test_emoji_outside_bmp_is_one(self) -> None:
        assert count_code_points("😀") == 1

    def test_combining_character_counts_separately(self) -> None:
        # e + 結合アキュート・アクセント は 2 コードポイント
        assert count_code_points("e\u0301") == 2

    def test_zwj_sequence_counts_each_code_point(self) -> None:
        # 家族の絵文字: 3 つの絵文字と 2 つの ZWJ
        assert count_code_points("👨\u200d👩\u200d👧") == 5

    def test_lone_surrogate_counts_one(self) -> None:
        assert count_code_points("\ud800") == 1

    def test_not_bytes(self) -> None:
        assert count_code_points("あ") != len("あ".encode())


class TestCountTextLengthCodePoints:
    def test_plain_text(self) -> None:
        assert count_text_length("こんにちは😀", _profile()) == 6

    def test_url_actual_counts_real_length(self) -> None:
        body = "詳細 https://example.com/a で"
        assert count_text_length(body, _profile()) == len(body)

    def test_url_fixed_23(self) -> None:
        # 「詳細 」3 + URL 23 + 「で」 1 は URL の後ろが ASCII 以外なので別扱い
        body = "詳細 https://example.com/very/long/path/to/page?x=1 で"
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == 3 + 23 + 2

    def test_multiple_urls_fixed_23(self) -> None:
        body = "http://a.example https://b.example/c"
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == 23 + 1 + 23

    def test_url_ends_before_non_ascii(self) -> None:
        body = "https://example.comです"
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == 23 + 2

    def test_url_ends_before_newline(self) -> None:
        body = "https://example.com\nend"
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == 23 + 4

    def test_url_switch_changes_result(self) -> None:
        body = "https://example.com/abc"
        assert count_text_length(body, _profile(url_count_method="actual")) == len(body)
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == 23

    def test_uppercase_scheme_is_url(self) -> None:
        assert (
            count_text_length("HTTPS://EXAMPLE.COM/x", _profile(url_count_method="fixed_23")) == 23
        )

    def test_no_scheme_is_not_url(self) -> None:
        body = "example.com/abc"
        assert count_text_length(body, _profile(url_count_method="fixed_23")) == len(body)


class TestCountTextLengthWeighted:
    def test_ascii_is_one(self) -> None:
        assert count_text_length("abc", _profile("weighted")) == 3

    def test_fullwidth_is_two(self) -> None:
        assert count_text_length("こんにちは", _profile("weighted")) == 10

    def test_emoji_is_two(self) -> None:
        assert count_text_length("😀", _profile("weighted")) == 2

    def test_mixed(self) -> None:
        assert count_text_length("Aあ", _profile("weighted")) == 3

    def test_url_fixed_23_with_weighted_body(self) -> None:
        body = "あ https://example.com/x い"
        profile = _profile("weighted", "fixed_23")
        assert count_text_length(body, profile) == 2 + 1 + 23 + 1 + 2

    def test_url_actual_with_weighted_body(self) -> None:
        body = "あ https://example.com/x"
        assert count_text_length(body, _profile("weighted", "actual")) == 2 + 1 + len(
            "https://example.com/x"
        )


class TestUnknownIdentifier:
    def test_unknown_count_method(self) -> None:
        with pytest.raises(ValueError):
            count_text_length("abc", _profile(count_method="graphemes"))

    def test_unknown_url_count_method(self) -> None:
        with pytest.raises(ValueError):
            count_text_length("abc", _profile(url_count_method="short"))

    def test_unknown_identifier_with_url_in_body(self) -> None:
        with pytest.raises(ValueError):
            count_text_length("https://example.com", _profile(url_count_method="x"))
