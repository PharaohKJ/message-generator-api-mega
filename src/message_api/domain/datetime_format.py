"""日時を曜日つきの文字列にする（プロンプトと警告メッセージで共通に使う）。"""

from __future__ import annotations

import re
from datetime import date, datetime

_WEEKDAYS_JA = "月火水木金土日"
_WEEKDAYS_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def format_datetime_with_weekday(value: datetime, language: str = "ja") -> str:
    """日時を曜日つきの文字列にする（例: ``2027-01-09 (土) 19:00 (+09:00)``）。

    曜日は日時が持つタイムゾーンの暦で決める。出力言語が en のときは英語の曜日にする。
    """
    names = _WEEKDAYS_EN if language.lower().startswith("en") else tuple(_WEEKDAYS_JA)
    offset = value.strftime("%z")
    offset_text = f" ({offset[:3]}:{offset[3:]})" if offset else ""
    return f"{value:%Y-%m-%d} ({names[value.weekday()]}) {value:%H:%M}{offset_text}"


def format_date_with_weekday(value: date, language: str = "ja") -> str:
    """日付を曜日つきの文字列にする（例: ``2026-05-01 (金)``）。"""
    names = _WEEKDAYS_EN if language.lower().startswith("en") else tuple(_WEEKDAYS_JA)
    return f"{value:%Y-%m-%d} ({names[value.weekday()]})"


_ISO_DATE = r"(\d{4})-(\d{2})-(\d{2})"
_ISO_TIME = r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?"
_ISO_VALUE = re.compile(rf"{_ISO_DATE}(?:T({_ISO_TIME}))?", re.ASCII)


def annotate_iso_value(value: str) -> str:
    """ISO 8601 の日付または日時だけの値に、曜日の注記を添える。
    値全体が ``YYYY-MM-DD``、または ``YYYY-MM-DDTHH:MM[:SS[.fff]][Z|±HH:MM]`` に一致し、
    暦として存在する日付のときだけ注記する（例: ``2026-05-10`` → ``2026-05-10 (日)``、
    ``2026-05-10T09:00+09:00`` → ``2026-05-10 (日) 09:00+09:00``）。曜日は日付の部分の暦で
    決め、時刻とオフセットはそのまま残す。一致しない値は、そのまま返す。
    """
    match = _ISO_VALUE.fullmatch(value)
    if match is None:
        return value
    year, month, day, time_part = match.groups()
    try:
        weekday = date(int(year), int(month), int(day)).weekday()
    except ValueError:
        return value
    annotated = f"{year}-{month}-{day} ({_WEEKDAYS_JA[weekday]})"
    return annotated if time_part is None else f"{annotated} {time_part}"
