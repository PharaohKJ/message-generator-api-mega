"""日時を曜日つきの文字列にする（プロンプトと警告メッセージで共通に使う）。

曜日の表記は出力言語で変わる（ja は ``(土)``、en は ``(Sat)``）。表記は ``domain/i18n.py`` の表から
取り、どの関数も出力言語を必ず受け取る（省略すると日本語になる、という既定を持たせない）。
"""

from __future__ import annotations

import re
from datetime import date, datetime

from message_api.domain.i18n import weekday_label


def format_datetime_with_weekday(value: datetime, *, language: str) -> str:
    """日時を曜日つきの文字列にする（例: ``2027-01-09 (土) 19:00 (+09:00)``）。

    曜日は日時が持つタイムゾーンの暦で決め、出力言語の表記にする。
    """
    offset = value.strftime("%z")
    offset_text = f" ({offset[:3]}:{offset[3:]})" if offset else ""
    weekday = weekday_label(value.weekday(), language)
    return f"{value:%Y-%m-%d} ({weekday}) {value:%H:%M}{offset_text}"


def format_date_with_weekday(value: date, *, language: str) -> str:
    """日付を曜日つきの文字列にする（例: ``2026-05-01 (金)``、en は ``2026-05-01 (Fri)``）。"""
    return f"{value:%Y-%m-%d} ({weekday_label(value.weekday(), language)})"


_ISO_DATE = r"(\d{4})-(\d{2})-(\d{2})"
_ISO_TIME = r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d(?:\.\d+)?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)?"
_ISO_VALUE = re.compile(rf"{_ISO_DATE}(?:T({_ISO_TIME}))?", re.ASCII)


def annotate_iso_value(value: str, *, language: str) -> str:
    """ISO 8601 の日付または日時だけの値に、出力言語の曜日の注記を添える。

    値全体が ``YYYY-MM-DD``、または ``YYYY-MM-DDTHH:MM[:SS[.fff]][Z|±HH:MM]`` に一致し、
    暦として存在する日付のときだけ注記する（例: ``2026-05-10`` → ``2026-05-10 (日)``、
    ``2026-05-10T09:00+09:00`` → ``2026-05-10 (日) 09:00+09:00``。en は ``(Sun)``）。曜日は
    日付の部分の暦で決め、時刻とオフセットはそのまま残す。一致しない値は、そのまま返す。
    """
    match = _ISO_VALUE.fullmatch(value)
    if match is None:
        return value
    year, month, day, time_part = match.groups()
    try:
        weekday = date(int(year), int(month), int(day)).weekday()
    except ValueError:
        return value
    annotated = f"{year}-{month}-{day} ({weekday_label(weekday, language)})"
    return annotated if time_part is None else f"{annotated} {time_part}"
