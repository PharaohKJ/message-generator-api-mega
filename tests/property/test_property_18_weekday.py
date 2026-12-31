"""Property 18: 曜日の注記は暦と一致し（出力言語の表記で）、ISO 以外の値は変えない
**Validates: Requirements 8.5**
"""

from __future__ import annotations

import re
from datetime import date, time

from hypothesis import given
from hypothesis import strategies as st

from message_api.domain.datetime_format import annotate_iso_value

# 出力言語ごとの曜日の表記（月曜 = 0）。実装の表（domain/i18n.py）とは別に、ここで書いて照らす
_WEEKDAYS = {
    "ja": ("月", "火", "水", "木", "金", "土", "日"),
    "en": ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
}
_languages = st.sampled_from(sorted(_WEEKDAYS))
_dates = st.dates(min_value=date(1, 1, 1), max_value=date(9999, 12, 31))
_offsets = st.sampled_from(["", "Z", "+09:00", "-05:30", "+00:00"])


@given(_dates, _languages)
def test_日付の注記は暦の曜日に等しい(value: date, language: str) -> None:
    text = f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
    expected = f"{text} ({_WEEKDAYS[language][value.weekday()]})"
    assert annotate_iso_value(text, language=language) == expected


@given(_dates, st.times(), _offsets, _languages)
def test_日時は日付の部分の曜日を添え_時刻とオフセットを残す(
    value: date, clock: time, offset: str, language: str
) -> None:
    date_text = f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
    rest = f"{clock:%H:%M:%S}{offset}"
    result = annotate_iso_value(f"{date_text}T{rest}", language=language)
    assert result == f"{date_text} ({_WEEKDAYS[language][value.weekday()]}) {rest}"


@given(st.text(max_size=40), _languages)
def test_iso_の日付と日時以外の値は変わらない(value: str, language: str) -> None:
    pattern = r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?"
    if re.fullmatch(pattern, value, re.ASCII):
        return
    assert annotate_iso_value(value, language=language) == value
