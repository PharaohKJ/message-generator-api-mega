"""本文の日付・時刻・URL の照合（要件 14）。
本文から日付・時刻・URL を取り出し、根拠の値（Event の開始・終了日時、入力と Context に書かれた
値）と照合して、不一致の警告を作る。副作用はない。警告があっても Candidate を除かない
（日付・曜日・時刻の不一致で案を作り直すかどうかは、呼び出し側の責務）。記載漏れの警告は出さない。
判断した点（要件が定めていない部分）:
- 本文に曜日が添えてあり、相手の日付の曜日が決まらない場合（年のない日付に曜日の記載もない
  場合）は、曜日が等しいと確認できないので一致とみなさない。
- 根拠の日時は ``datetime`` が持つ年月日・時分をそのまま使う。本文の日付・時刻は、その
  タイムゾーンの値として扱うので、変換はしない。
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime

from message_api.domain.datetime_format import (
    format_date_with_weekday,
    format_datetime_with_weekday,
)
from message_api.domain.enums import ConsistencyTarget, ConsistencyValueType
from message_api.domain.i18n import strings_for
from message_api.domain.models import ConsistencyWarning

# 半角・全角の数字
_D = "[0-9０-９]"
# 本文の曜日は、出力言語によらず日本語と英語の両方を読み取る。表記は ``domain/i18n.py`` の表から取る
_WEEKDAYS = "".join(strings_for("ja").weekdays)
# 英語の曜日（略称と正式名）。月曜 = 0 の順で、先頭 3 文字（小文字）から添字を引く
_WEEKDAYS_EN = tuple(name.lower() for name in strings_for("en").weekdays)
_WD_EN = (
    r"Mon(?:day)?|Tue(?:s(?:day)?)?|Wed(?:nesday)?|Thu(?:r(?:s(?:day)?)?)?"
    r"|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?"
)

_URL_RE = re.compile(r"https?://[\x21-\x7e]+", re.IGNORECASE)

_DATE_RE = re.compile(
    rf"""
    (?<!{_D})(?<![/／\-－])
    (?:
        (?P<y1>{_D}{{4}})年(?P<m1>{_D}{{1,2}})月(?P<d1>{_D}{{1,2}})日
      | (?P<m2>{_D}{{1,2}})月(?P<d2>{_D}{{1,2}})日
      | (?P<y3>{_D}{{4}})[-－/／](?P<m3>{_D}{{1,2}})[-－/／](?P<d3>{_D}{{1,2}})(?!{_D})(?![/／])
      | (?P<m4>{_D}{{1,2}})[/／](?P<d4>{_D}{{1,2}})(?!{_D})(?![/／])
    )
    (?:
        [ 　]?[(（](?P<w1>[{_WEEKDAYS}])(?:曜日?)?[)）]
      | (?P<w2>[{_WEEKDAYS}])曜日?
      | [ ]?[(（](?P<w3>{_WD_EN})[)）]
      | [ ,]{{1,2}}(?P<w4>{_WD_EN})(?![A-Za-z])
    )?
    """,
    re.VERBOSE | re.IGNORECASE,
)

_TIME_RE = re.compile(
    rf"""
    (?<!{_D})(?<![:：])
    (?<![+＋])
    (?P<ap>午前|午後)?[ 　]?
    (?:
        (?P<h1>{_D}{{1,2}})[:：](?P<mi1>{_D}{{2}})(?![:：])
      | (?P<h2>{_D}{{1,2}})時(?!間)(?:(?P<mi2>{_D}{{1,2}})分)?
    )
    (?!{_D})
    """,
    re.VERBOSE,
)


_SIGN = "[+＋\\-−－]"
_ISO_OFFSET = rf"{_SIGN}{_D}{{2}}:?{_D}{{2}}"
# UTC オフセット（時刻として拾わないよう、時刻を探す前に空白へ置き換える）:
# 括弧内のオフセット、UTC/GMT つきのオフセット、秒の有無や T の大小を問わない ISO 日時の末尾
_OFFSET_RE = re.compile(
    rf"""
    (?<=[(（])[ 　]*(?:(?:utc|gmt)[ 　]*)?{_SIGN}[ 　]*{_D}{{1,2}}(?:[:：]{_D}{{2}})?[ 　]*(?=[)）])
  | (?:utc|gmt)[ 　]*{_SIGN}[ 　]*{_D}{{1,2}}(?:[:：]{_D}{{2}})?
  | (?<=[Tt]{_D}{{2}}:{_D}{{2}}){_ISO_OFFSET}
  | (?<=[Tt]{_D}{{2}}:{_D}{{2}}:{_D}{{2}}){_ISO_OFFSET}
  | (?<=[Tt]{_D}{{2}}:{_D}{{2}}:{_D}{{2}}\.{_D}){_ISO_OFFSET}
  | (?<={_D}{{4}}[-/－／]{_D}{{2}}[-/－／]{_D}{{2}}[ 　]{_D}{{2}}:{_D}{{2}}:{_D}{{2}}){_ISO_OFFSET}
    """,
    re.VERBOSE | re.IGNORECASE,
)


@dataclass(frozen=True)
class ExtractedDate:
    """本文から取り出した日付。``year`` と ``weekday`` は記載があるときだけ値を持つ。"""

    year: int | None
    month: int
    day: int
    weekday: int | None  # 月曜 = 0（datetime.weekday() と同じ）
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class ExtractedTime:
    """本文から取り出した時刻（24 時間制に直した時と分）。"""

    hour: int
    minute: int
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class ExtractedUrl:
    """本文から取り出した URL。"""

    url: str
    text: str
    start: int
    end: int


@dataclass(frozen=True)
class ExtractedValues:
    """本文から取り出した日付・時刻・URL。"""

    dates: tuple[ExtractedDate, ...]
    times: tuple[ExtractedTime, ...]
    urls: tuple[ExtractedUrl, ...]


def _to_int(text: str) -> int:
    """半角・全角の数字の文字列を整数にする。"""
    return int(text)


def _valid_day(year: int | None, month: int, day: int) -> bool:
    """月日が暦の上であり得るかを返す。年がなければ閏年として扱う。"""
    if not 1 <= month <= 12:
        return False
    last = calendar.monthrange(year if year is not None else 2000, month)[1]
    return 1 <= day <= last


def extract_values(text: str) -> ExtractedValues:
    """要件 12.2: 文字列から日付・時刻・URL を取り出す。

    位置は ``text`` の先頭から数えたコードポイント単位（Python の str の添字と同じ）。
    URL の内部にある数字などを日付・時刻と誤認しないよう、URL の範囲は空白に置き換えて
    から日付と時刻を探す。
    """
    urls = tuple(
        ExtractedUrl(url=m.group(0), text=m.group(0), start=m.start(), end=m.end())
        for m in _URL_RE.finditer(text)
    )
    masked = text
    for u in urls:
        masked = masked[: u.start] + " " * (u.end - u.start) + masked[u.end :]
    masked = _OFFSET_RE.sub(lambda m: " " * len(m.group(0)), masked)

    dates: list[ExtractedDate] = []
    for m in _DATE_RE.finditer(masked):
        g = m.groupdict()
        for suffix in ("1", "2", "3", "4"):
            if g.get(f"m{suffix}") is not None:
                year_s = g.get(f"y{suffix}")
                year = _to_int(year_s) if year_s is not None else None
                month = _to_int(g[f"m{suffix}"] or "")
                day = _to_int(g[f"d{suffix}"] or "")
                break
        else:  # pragma: no cover - 正規表現の構造上ここには来ない
            continue
        if not _valid_day(year, month, day):
            continue
        wd_s = g.get("w1") or g.get("w2")
        wd_en = g.get("w3") or g.get("w4")
        weekday: int | None = None
        if wd_s:
            weekday = _WEEKDAYS.index(wd_s)
        elif wd_en:
            # IGNORECASE は ſ（長い s）も s として照合するので、casefold で畳んでから引く
            key = wd_en[:3].casefold()
            weekday = _WEEKDAYS_EN.index(key) if key in _WEEKDAYS_EN else None
        dates.append(
            ExtractedDate(
                year=year,
                month=month,
                day=day,
                weekday=weekday,
                text=text[m.start() : m.end()],
                start=m.start(),
                end=m.end(),
            )
        )

    times: list[ExtractedTime] = []
    for m in _TIME_RE.finditer(masked):
        hour_s = m.group("h1") or m.group("h2")
        minute_s = m.group("mi1") or m.group("mi2")
        hour = _to_int(hour_s)
        minute = _to_int(minute_s) if minute_s else 0  # 分の記載がなければ 0 分（要件 12.8）
        if minute > 59:
            continue
        ap = m.group("ap")
        if ap is None:
            if hour > 23:
                continue
        else:
            if hour > 12:
                continue
            # 午前 12 時 = 0 時、午後 12 時 = 12 時、午後 1〜11 時 = 13〜23 時
            hour = hour % 12 + (12 if ap == "午後" else 0)
        times.append(
            ExtractedTime(
                hour=hour,
                minute=minute,
                text=text[m.start() : m.end()],
                start=m.start(),
                end=m.end(),
            )
        )

    return ExtractedValues(dates=tuple(dates), times=tuple(times), urls=urls)


def normalize_url(url: str) -> str:
    """要件 12.9: スキームとホスト名の英字を小文字にそろえた比較用の文字列を返す。

    ユーザー情報、ポート、パス以降は変えない。
    """
    scheme, sep, rest = url.partition("://")
    if not sep:
        return url
    cut = len(rest)
    for ch in "/?#":
        idx = rest.find(ch)
        if idx != -1:
            cut = min(cut, idx)
    authority, tail = rest[:cut], rest[cut:]
    userinfo, at, hostport = authority.rpartition("@")
    if hostport.startswith("["):
        close = hostport.find("]")
        host, port = hostport[: close + 1], hostport[close + 1 :]
    else:
        host, colon, port_digits = hostport.rpartition(":")
        if colon and port_digits.isdigit():
            port = colon + port_digits
        else:
            host, port = hostport, ""
    return f"{scheme.lower()}://{userinfo}{at}{host.lower()}{port}{tail}"


def urls_match(a: str, b: str) -> bool:
    """要件 12.9: スキームとホスト名の大文字小文字を除いて完全に等しいかを返す。"""
    return normalize_url(a) == normalize_url(b)


def dates_match(body_date: ExtractedDate, event_date: ExtractedDate) -> bool:
    """要件 12.8: 本文の日付が相手の日付と一致するかを返す。

    年は両方に記載があるときだけ比べる。本文に曜日が添えてあれば、相手の曜日と等しい
    ことも条件にする。相手の曜日は、年があれば暦から求め、なければ記載の曜日を使う。
    どちらも決まらなければ一致とみなさない。
    """
    if body_date.month != event_date.month or body_date.day != event_date.day:
        return False
    if (
        body_date.year is not None
        and event_date.year is not None
        and body_date.year != event_date.year
    ):
        return False
    if body_date.weekday is not None:
        if event_date.year is not None:
            event_weekday: int | None = date(
                event_date.year, event_date.month, event_date.day
            ).weekday()
        else:
            event_weekday = event_date.weekday
        if event_weekday != body_date.weekday:
            return False
    return True


def times_match(body_time: ExtractedTime, event_time: ExtractedTime) -> bool:
    """要件 12.8: 24 時間制に直した時と分が等しいかを返す。"""
    return body_time.hour == event_time.hour and body_time.minute == event_time.minute


@dataclass(frozen=True)
class _EventValue:
    """照合に使う Event_Info 側の値 1 件。"""

    field: str
    text: str  # 警告に載せる値の文字列
    date: ExtractedDate | None = None
    time: ExtractedTime | None = None
    url: str | None = None


def _datetime_values(field: str, value: datetime) -> list[_EventValue]:
    """日時 1 件から日付の値と時刻の値を作る。年月日・時分は datetime のものをそのまま使う。"""
    text = value.isoformat()
    return [
        _EventValue(
            field=field,
            text=text,
            date=ExtractedDate(
                value.year,
                value.month,
                value.day,
                value.weekday(),
                text,
                0,
                0,
            ),
        ),
        _EventValue(
            field=field,
            text=text,
            time=ExtractedTime(value.hour, value.minute, text, 0, 0),
        ),
    ]


@dataclass(frozen=True)
class ReferenceText:
    """照合の根拠にする文字列。``source`` は出どころ（例 ``instruction``、``info:会場``）。"""

    source: str
    text: str


_EVENT_SOURCES = ("event.starts_at", "event.ends_at")
_VALUE_TYPE_LABELS = {
    ConsistencyValueType.DATE: "日付",
    ConsistencyValueType.TIME: "時刻",
    ConsistencyValueType.URL: "URL",
}
_SOURCE_LABELS = {
    "event.starts_at": "Event の開始日時",
    "event.ends_at": "Event の終了日時",
    "instruction": "指示",
    "bullet_points": "書きたい要点",
    "draft_message": "下書き",
    "project.name": "Project 名",
    "event.name": "Event 名",
    "today": "今日の日付",
}


def _source_label(source: str) -> str:
    if source in _SOURCE_LABELS:
        return _SOURCE_LABELS[source]
    kind, _, name = source.partition(":")
    if kind == "info" and name:
        return f"情報「{name}」"
    if kind == "document" and name:
        return f"文書「{name}」"
    return source


def _expected_values(
    event_range: tuple[datetime | None, datetime | None],
    reference_texts: Sequence[ReferenceText],
    language: str,
) -> list[_EventValue]:
    """根拠の値を集める。Event の開始・終了日時、続けて ``reference_texts`` の順。"""
    values: list[_EventValue] = []
    for source, moment in zip(_EVENT_SOURCES, event_range, strict=True):
        if moment is not None:
            shown = format_datetime_with_weekday(moment, language=language)
            values.extend(replace(v, text=shown) for v in _datetime_values(source, moment))
    for ref in reference_texts:
        found = extract_values(ref.text)
        values.extend(_EventValue(field=ref.source, text=d.text, date=d) for d in found.dates)
        values.extend(_EventValue(field=ref.source, text=t.text, time=t) for t in found.times)
        values.extend(_EventValue(field=ref.source, text=u.url, url=u.url) for u in found.urls)
    return values


def _reference_mismatch(
    target: ConsistencyTarget,
    value_type: ConsistencyValueType,
    same_kind: list[_EventValue],
    matched_text: str,
    start: int,
    end: int,
) -> ConsistencyWarning:
    sources: list[str] = []
    expected: list[str] = []
    for v in same_kind:
        if (v.field, v.text) not in zip(sources, expected, strict=True):
            sources.append(v.field)
            expected.append(v.text)
    where = "下書き" if target is ConsistencyTarget.DRAFT_MESSAGE else "本文"
    shown = "、".join(f"{_source_label(s)}（{t}）" for s, t in zip(sources, expected, strict=True))
    label = _VALUE_TYPE_LABELS[value_type]
    message = f"{where}の{label}「{matched_text}」が{shown}のどれとも一致しません"
    return ConsistencyWarning(
        target=target,
        value_type=value_type,
        matched_text=matched_text,
        start=start,
        end=end,
        sources=tuple(sources),
        expected_values=tuple(expected),
        message=message,
    )


def _today_value(today: date, language: str) -> _EventValue:
    """今日の日付を、照合の根拠の値 1 件にする。"""
    shown = format_date_with_weekday(today, language=language)
    return _EventValue(
        field="today",
        text=shown,
        date=ExtractedDate(today.year, today.month, today.day, today.weekday(), shown, 0, 0),
    )


def find_consistency_warnings(
    body: str,
    event_range: tuple[datetime | None, datetime | None],
    reference_texts: Sequence[ReferenceText],
    *,
    target: ConsistencyTarget = ConsistencyTarget.CANDIDATE,
    today: date | None = None,
    language: str,
) -> list[ConsistencyWarning]:
    """本文の日付・時刻・URL を根拠の値と照合して、不一致の警告を本文中の位置の順に返す。
    根拠の値は、Event の開始・終了日時（``event_range``）と、``reference_texts`` から取り出した
    日付・時刻・URL。同じ種類の根拠の値が 1 つもなければ、その種類の警告は出さない。
    ``today``（system プロンプトに入れた今日の日付）は、ほかに日付の根拠があるときだけ、
    日付の根拠に加える。今日の日付だけを根拠にして警告を出すことはしない。
    曜日つきの日付は、暦と一致しなければ不一致になる。記載漏れの警告は出さない。
    警告に載せる根拠の値のうち、Event の日時と今日の日付の曜日は、``language``（出力言語）の
    表記にする（``domain/i18n.py``）。
    """
    extracted = extract_values(body)
    values = _expected_values(event_range, reference_texts, language)
    event_dates = [v for v in values if v.date is not None]
    if event_dates and today is not None:
        event_dates.append(_today_value(today, language))
    event_times = [v for v in values if v.time is not None]
    event_urls = [v for v in values if v.url is not None]
    warnings: list[ConsistencyWarning] = []
    if event_dates:
        for d in extracted.dates:
            if not any(v.date is not None and dates_match(d, v.date) for v in event_dates):
                warnings.append(
                    _reference_mismatch(
                        target, ConsistencyValueType.DATE, event_dates, d.text, d.start, d.end
                    )
                )
    if event_times:
        for t in extracted.times:
            if not any(v.time is not None and times_match(t, v.time) for v in event_times):
                warnings.append(
                    _reference_mismatch(
                        target, ConsistencyValueType.TIME, event_times, t.text, t.start, t.end
                    )
                )
    if event_urls:
        for u in extracted.urls:
            if not any(v.url is not None and urls_match(u.url, v.url) for v in event_urls):
                warnings.append(
                    _reference_mismatch(
                        target, ConsistencyValueType.URL, event_urls, u.text, u.start, u.end
                    )
                )
    warnings.sort(key=lambda w: w.start if w.start is not None else 0)
    return warnings


def has_datetime_mismatch(warnings: Sequence[ConsistencyWarning]) -> bool:
    """日付・曜日・時刻の不一致があるか。URL の不一致は含めない（作り直しの対象にしない）。"""
    return any(
        w.value_type in (ConsistencyValueType.DATE, ConsistencyValueType.TIME) for w in warnings
    )
