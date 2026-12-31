"""日時・URL の抽出と照合（要件 14）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

import pytest

from message_api.domain.consistency import (
    ReferenceText,
    extract_values,
    find_consistency_warnings,
    has_datetime_mismatch,
    normalize_url,
)
from message_api.domain.enums import ConsistencyTarget, ConsistencyValueType
from message_api.domain.models import ConsistencyWarning

JST = timezone(timedelta(hours=9))
# 2025-05-10 は土曜日
START = datetime(2025, 5, 10, 14, 0, tzinfo=JST)


def _find(
    body: str,
    start: datetime | None = START,
    end: datetime | None = None,
    refs: tuple[ReferenceText, ...] = (),
    **kwargs: object,
) -> list[ConsistencyWarning]:
    kwargs.setdefault("language", "ja")
    return find_consistency_warnings(body, (start, end), refs, **kwargs)  # type: ignore[arg-type]


def _types(ws: list[ConsistencyWarning]) -> list[ConsistencyValueType]:
    return [w.value_type for w in ws]


# ---- 抽出（12.2） ----


@pytest.mark.parametrize(
    ("text", "year", "month", "day"),
    [
        ("2025年5月10日", 2025, 5, 10),
        ("5月10日", None, 5, 10),
        ("5/10", None, 5, 10),
        ("2025-05-10", 2025, 5, 10),
        ("２０２５年５月１０日", 2025, 5, 10),
        ("５／１０", None, 5, 10),
        ("2025/5/10", 2025, 5, 10),
    ],
)
def test_extract_date_notations(text: str, year: int | None, month: int, day: int) -> None:
    got = extract_values(f"開催は{text}です").dates
    assert len(got) == 1
    d = got[0]
    assert (d.year, d.month, d.day) == (year, month, day)
    assert d.text == text


def test_extract_ignores_relative_and_invalid_dates() -> None:
    assert extract_values("明日と今週末に会いましょう").dates == ()
    assert extract_values("2月30日と13/45").dates == ()


def test_extract_weekday() -> None:
    d = extract_values("5月10日(土)").dates[0]
    assert d.weekday == 5
    assert d.text == "5月10日(土)"
    assert extract_values("5月10日（土曜日）").dates[0].weekday == 5
    assert extract_values("5月10日").dates[0].weekday is None


@pytest.mark.parametrize(
    ("text", "hour", "minute"),
    [
        ("14:00", 14, 0),
        ("14時30分", 14, 30),
        ("午後2時", 14, 0),
        ("午前9時15分", 9, 15),
        ("午前12時", 0, 0),
        ("午後12時", 12, 0),
        ("１４：３０", 14, 30),
        ("14時", 14, 0),
    ],
)
def test_extract_time_notations(text: str, hour: int, minute: int) -> None:
    got = extract_values(f"開始は{text}から").times
    assert len(got) == 1
    assert (got[0].hour, got[0].minute) == (hour, minute)
    assert got[0].text == text


def test_extract_time_ignores_duration() -> None:
    assert extract_values("所要時間は2時間です").times == ()


def test_extract_url_boundaries() -> None:
    body = "詳細は https://Example.com/a?b=1 です http://x.jp/あ"
    urls = extract_values(body).urls
    assert [u.url for u in urls] == ["https://Example.com/a?b=1", "http://x.jp/"]


def test_extract_does_not_read_url_digits_as_date_or_time() -> None:
    v = extract_values("https://example.com/2025/5/10/14:00")
    assert v.dates == () and v.times == ()


def test_positions_are_code_points() -> None:
    body = "😀😀5月10日"  # 絵文字は 1 コードポイント
    d = extract_values(body).dates[0]
    assert (d.start, d.end) == (2, 7)
    assert body[d.start : d.end] == "5月10日"


# ---- 照合（12.3、12.8） ----


# ---- URL（12.9） ----


def test_normalize_url_keeps_non_host_parts() -> None:
    assert normalize_url("HTTP://User@Ex.COM:8080/A?B#C") == "http://User@ex.com:8080/A?B#C"


# ---- 警告の内容（12.3、12.4、12.5） ----


@pytest.mark.parametrize(
    ("text", "weekday"),
    [
        ("2027-01-09 (Sat) 19:00", 5),
        ("2027-01-09 (tue)", 1),
        ("2027-01-09 Saturday", 5),
        ("1/9, Sat", 5),
        ("2027-01-09 Sunrise", None),
    ],
)
def test_english_weekday_is_extracted(text: str, weekday: int | None) -> None:
    dates = extract_values(text).dates
    assert len(dates) == 1
    assert dates[0].weekday == weekday


def test_long_s_does_not_crash_weekday_lookup() -> None:
    dates = extract_values("2027-01-09 (ſat)").dates
    assert [d.weekday for d in dates] in ([None], [5])


@pytest.mark.parametrize(
    "text",
    [
        "19:00 (utc-05:00)",
        "19:00 (−05:00)",
        "19:00 (UTC -05:00)",
        "19:00 (GMT－05:00)",
    ],
)
def test_negative_utc_offsets_are_not_times(text: str) -> None:
    assert [t.hour for t in extract_values(text).times] == [19]


def test_iso_timestamp_with_negative_offset_yields_no_time() -> None:
    assert extract_values("2027-01-09T19:00:00-05:00").times == ()


def test_offsets_without_seconds_or_with_spaces_are_not_times() -> None:
    assert [t.hour for t in extract_values("19:00 ( -05:00)").times] == [19]
    assert [t.hour for t in extract_values("2027-01-09T19:00-05:00").times] == [19]
    assert [t.hour for t in extract_values("19:00-21:00").times] == [19, 21]


@pytest.mark.parametrize(
    "text",
    [
        "19:00 (  -05:00)",
        "2027-01-09t19:00-05:00",
        "19:00 (UTC -05:00)",
        "19:00 UTC-5:00",
    ],
)
def test_offsets_with_extra_spaces_or_lowercase_t_are_not_times(text: str) -> None:
    assert [t.hour for t in extract_values(text).times] == [19]


_URL_A = "https://example.com/a"
_URL_B = "https://example.com/b"
_URL_C = "https://example.com/c"


def test_offset_after_seconds_with_space_separator_is_not_a_time() -> None:
    assert [t.hour for t in extract_values("2027-01-09 19:00:00-05:00").times] == []
    assert [t.hour for t in extract_values("19:00 (－０５：００)").times] == [19]


def test_time_range_with_seconds_keeps_its_end_time() -> None:
    assert [t.hour for t in extract_values("19:00:00-21:00").times] == [21]
    assert [t.hour for t in extract_values("2027-01-09 19:00:00-05:00").times] == []


# ---- 照合（根拠は Event の日時と ReferenceText） ----


def test_no_basis_means_no_warning() -> None:
    assert _find("5月11日 20時 https://a.example/", None) == []


def test_matching_values_have_no_warnings() -> None:
    assert _find("5月10日(土) 14時から。5/10 午後2:00") == []


def test_year_omitted_compares_month_day_only() -> None:
    assert _find("5月10日") == []
    assert _types(_find("5月11日")) == [ConsistencyValueType.DATE]


def test_different_year_is_mismatch() -> None:
    assert _types(_find("2026年5月10日")) == [ConsistencyValueType.DATE]
    assert _types(_find("２０２６年５月１０日")) == [ConsistencyValueType.DATE]


def test_weekday_match_and_mismatch() -> None:
    assert _find("5月10日（土）") == []
    assert _types(_find("5月10日（日）")) == [ConsistencyValueType.DATE]
    assert _types(_find("2025-05-10 (Sun)")) == [ConsistencyValueType.DATE]


def test_am_pm_converted_to_24h_and_minutes_omitted_mean_zero() -> None:
    assert _find("午後2時") == []
    assert _find("14時") == []
    assert _types(_find("午前2時")) == [ConsistencyValueType.TIME]
    assert _types(_find("14時30分")) == [ConsistencyValueType.TIME]


def test_event_timezone_is_used_as_is() -> None:
    utc_start = datetime(2025, 5, 10, 5, 0, tzinfo=UTC)
    assert _find("5月10日 5時", utc_start) == []
    assert _types(_find("5月10日 14時", utc_start)) == [ConsistencyValueType.TIME]


def test_midnight_crossing_uses_event_timezone_date() -> None:
    late = datetime(2025, 5, 10, 23, 30, tzinfo=JST)  # UTC では 5/10 14:30
    assert _find("5月10日 23:30", late) == []
    assert _types(_find("5月11日", late)) == [ConsistencyValueType.DATE]


def test_url_matches_ignoring_case_of_scheme_and_host_only() -> None:
    refs = (ReferenceText("info:URL", "https://example.com/Path"),)
    assert _find("HTTPS://EXAMPLE.com/Path", None, refs=refs) == []
    ws = _find("https://example.com/path", None, refs=refs)
    assert _types(ws) == [ConsistencyValueType.URL]  # パスの大文字小文字は区別する
    assert ws[0].sources == ("info:URL",)


def test_mismatch_warning_contents_and_all_same_type_values() -> None:
    end = datetime(2025, 5, 10, 16, 0, tzinfo=JST)
    body = "開催: 5月12日 14:00"
    ws = _find(body, START, end, target=ConsistencyTarget.DRAFT_MESSAGE)
    assert len(ws) == 1
    w = ws[0]
    assert w.target is ConsistencyTarget.DRAFT_MESSAGE
    assert w.value_type is ConsistencyValueType.DATE
    assert w.matched_text == "5月12日"
    assert (w.start, w.end) == (body.index("5月12日"), body.index("5月12日") + 5)
    assert w.sources == ("event.starts_at", "event.ends_at")
    assert w.expected_values == ("2025-05-10 (土) 14:00 (+09:00)", "2025-05-10 (土) 16:00 (+09:00)")
    assert w.message.startswith("下書きの日付「5月12日」")


def test_one_warning_per_mismatched_occurrence_in_position_order() -> None:
    ws = _find("5月11日と5月12日、そして20時")
    assert [w.matched_text for w in ws] == ["5月11日", "5月12日", "20時"]
    assert [w.start for w in ws] == sorted(w.start for w in ws if w.start is not None)


def test_no_mismatch_when_basis_has_no_same_type_value() -> None:
    refs = (ReferenceText("info:会場", "中央公園"),)
    assert _find("5月11日 20時 https://a.example/", None, refs=refs) == []
    only_date = (ReferenceText("info:締切", "2025-05-03"),)
    assert _find("20時", None, refs=only_date) == []  # 時刻の根拠がなければ時刻は照合しない


def test_reference_text_values_are_also_basis() -> None:
    refs = (
        ReferenceText("info:締切", "2026-05-03"),
        ReferenceText("document:概要", "受付は 10:30 から https://a.example/x"),
    )
    body = "5/3 に締切、10時30分から受付 https://A.example/x"
    assert _find(body, None, refs=refs) == []
    ws = _find("5/4 に締切、11時から受付", None, refs=refs)
    assert _types(ws) == [ConsistencyValueType.DATE, ConsistencyValueType.TIME]
    assert ws[0].sources == ("info:締切",)
    assert ws[1].sources == ("document:概要",)
    assert has_datetime_mismatch(ws)


def test_today_is_a_date_basis_only_when_other_date_basis_exists() -> None:
    """今日の日付（system プロンプトに入れた日付）は、ほかの日付の根拠と並べて照合する。"""
    today = date(2025, 5, 1)  # 木曜日
    assert _types(_find("本日 5/1（木）から受付、5/10 開催")) == [ConsistencyValueType.DATE]
    assert _find("本日 5/1（木）から受付、5/10 開催", today=today) == []
    assert _types(_find("5/1（金）から受付", today=today)) == [ConsistencyValueType.DATE]
    # 今日の日付だけを根拠にして警告を出さない
    assert _find("5月2日に開催", None, today=today) == []


def test_today_appears_in_mismatch_sources() -> None:
    ws = _find("5月12日", today=date(2025, 5, 1))
    assert ws[0].sources == ("event.starts_at", "today")
    assert ws[0].expected_values == ("2025-05-10 (土) 14:00 (+09:00)", "2025-05-01 (木)")
    assert "今日の日付（2025-05-01 (木)）" in ws[0].message


def test_根拠の値の曜日は出力言語の表記になる() -> None:
    """en では、警告に載せる Event の日時と今日の日付の曜日が英語の表記（(Sat) など）になる。"""
    ws = _find("5/12 (Mon)", today=date(2025, 5, 1), language="en")
    assert ws[0].expected_values == ("2025-05-10 (Sat) 14:00 (+09:00)", "2025-05-01 (Thu)")
    assert "今日の日付（2025-05-01 (Thu)）" in ws[0].message


def test_url_mismatch_is_not_datetime_mismatch() -> None:
    refs = (ReferenceText("info:URL", "https://a.example/x"),)
    ws = _find("https://b.example/y", None, refs=refs)
    assert _types(ws) == [ConsistencyValueType.URL]
    assert not has_datetime_mismatch(ws)


def test_missing_values_are_never_reported() -> None:
    refs = (ReferenceText("instruction", "5月10日 19時 https://a.example/"),)
    assert _find("お知らせです", START, refs=refs) == []


def test_english_weekday_mismatch_is_detected() -> None:
    assert _find("2025-05-10 (Sat) 14:00") == []
    assert _types(_find("2025-05-10 Sunday")) == [ConsistencyValueType.DATE]


def test_extra_text_dates_without_year_compare_month_day() -> None:
    refs = (ReferenceText("info:開催日", "5月3日"),)
    assert _find("5/3", None, refs=refs) == []
    assert _types(_find("5/4", None, refs=refs)) == [ConsistencyValueType.DATE]


def test_utc_offsets_are_not_read_as_times() -> None:
    assert _find("開催は 14:00 (UTC+9)") == []
    assert _find("2025-05-10T14:00:00+09:00") == []


def test_warning_round_trips_through_dict() -> None:
    w = _find("5月11日", START, refs=(ReferenceText("instruction", "5/10"),))[0]
    assert ConsistencyWarning.from_dict(w.to_dict()) == w
