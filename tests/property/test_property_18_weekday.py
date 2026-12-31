"""Property 18: 曜日の注記は暦と一致し、ISO 以外の値は変えない
**Validates: Requirements 8.5**
"""

from __future__ import annotations

import re
from datetime import date, time

from hypothesis import given
from hypothesis import strategies as st

from message_api.domain.datetime_format import annotate_iso_value

_WEEKDAYS = "月火水木金土日"
_dates = st.dates(min_value=date(1, 1, 1), max_value=date(9999, 12, 31))
_offsets = st.sampled_from(["", "Z", "+09:00", "-05:30", "+00:00"])


@given(_dates)
def test_日付の注記は暦の曜日に等しい(value: date) -> None:
    text = f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
    assert annotate_iso_value(text) == f"{text} ({_WEEKDAYS[value.weekday()]})"


@given(_dates, st.times(), _offsets)
def test_日時は日付の部分の曜日を添え_時刻とオフセットを残す(
    value: date, clock: time, offset: str
) -> None:
    date_text = f"{value.year:04d}-{value.month:02d}-{value.day:02d}"
    rest = f"{clock:%H:%M:%S}{offset}"
    result = annotate_iso_value(f"{date_text}T{rest}")
    assert result == f"{date_text} ({_WEEKDAYS[value.weekday()]}) {rest}"


@given(st.text(max_size=40))
def test_iso_の日付と日時以外の値は変わらない(value: str) -> None:
    pattern = r"\d{4}-\d{2}-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?"
    if re.fullmatch(pattern, value, re.ASCII):
        return
    assert annotate_iso_value(value) == value
