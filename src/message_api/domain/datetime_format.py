"""日時を曜日つきの文字列にする（プロンプトと警告メッセージで共通に使う）。"""

from __future__ import annotations

from datetime import datetime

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
