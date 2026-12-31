"""出力言語ごとに変わる文字列の管理（i18n）。

出力言語（Style_Parameters の ``output_language``）で表記が変わる文字列は、すべてこのモジュールの
表（``_CATALOG``）に置く。曜日や日時を書く処理（system プロンプトの今日の日付、背景資料の Event の
日時と Info の曜日の注記、整合性の警告に載せる根拠の値）は、ここの関数だけを通して文字列を得る。
新しい言語を足すときは、``_CATALOG`` に 1 項目を足す。

言語の指定は、大文字小文字と地域の部分（``en-US`` の ``-US``）を無視して、表にある言語に寄せる。
表にない言語は、既定の ``ja`` として扱う。
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_LANGUAGE = "ja"


@dataclass(frozen=True)
class LanguageStrings:
    """1 つの言語の文字列。``weekdays`` は月曜から日曜の順（``date.weekday()`` の添字）。"""

    weekdays: tuple[str, str, str, str, str, str, str]


_CATALOG: dict[str, LanguageStrings] = {
    "ja": LanguageStrings(weekdays=("月", "火", "水", "木", "金", "土", "日")),
    "en": LanguageStrings(weekdays=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")),
}

SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(_CATALOG)


def resolve_language(language: str | None) -> str:
    """言語の指定を、表にある言語の名前にする（``"EN-us"`` → ``"en"``、未知の言語 → ``"ja"``）。"""
    if not language:
        return DEFAULT_LANGUAGE
    primary = language.strip().lower().replace("_", "-").split("-", 1)[0]
    return primary if primary in _CATALOG else DEFAULT_LANGUAGE


def strings_for(language: str | None) -> LanguageStrings:
    """言語の文字列の組を返す。"""
    return _CATALOG[resolve_language(language)]


def weekday_label(weekday: int, language: str | None) -> str:
    """曜日の表記を返す（月曜 = 0。ja は ``土``、en は ``Sat``）。"""
    return strings_for(language).weekdays[weekday]
