"""出力言語ごとの文字列（domain/i18n.py）のテスト。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from message_api.app.catalog import DEFAULT_STYLE_OPTIONS
from message_api.domain.datetime_format import (
    format_date_with_weekday,
    format_datetime_with_weekday,
)
from message_api.domain.i18n import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    resolve_language,
    weekday_label,
)

JST = timezone(timedelta(hours=9))


@pytest.mark.parametrize(
    ("language", "expected"),
    [("ja", "ja"), ("en", "en"), ("EN", "en"), ("en-US", "en"), ("en_GB", "en"), ("ja-JP", "ja")],
)
def test_言語の指定は表にある言語に寄せる(language: str, expected: str) -> None:
    assert resolve_language(language) == expected


@pytest.mark.parametrize("language", [None, "", "fr", "zz-ZZ"])
def test_表にない言語は既定の_ja_になる(language: str | None) -> None:
    assert resolve_language(language) == DEFAULT_LANGUAGE == "ja"


def test_曜日の表記() -> None:
    # 2026-05-16 は土曜日（weekday() == 5）
    assert weekday_label(date(2026, 5, 16).weekday(), "ja") == "土"
    assert weekday_label(date(2026, 5, 16).weekday(), "en") == "Sat"


def test_スタイルで選べる出力言語は_すべて表にある() -> None:
    assert set(DEFAULT_STYLE_OPTIONS["output_language"]) <= set(SUPPORTED_LANGUAGES)


def test_日付と日時の書式化は出力言語の曜日を使う() -> None:
    moment = datetime(2027, 3, 20, 10, 0, tzinfo=JST)
    assert format_datetime_with_weekday(moment, language="ja") == "2027-03-20 (土) 10:00 (+09:00)"
    assert format_datetime_with_weekday(moment, language="en") == "2027-03-20 (Sat) 10:00 (+09:00)"
    assert format_date_with_weekday(moment.date(), language="en") == "2027-03-20 (Sat)"
