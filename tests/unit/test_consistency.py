"""日時・URL の抽出と照合（要件 12.2〜12.5、12.8〜12.10）の単体テスト。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from message_api.domain.consistency import (
    extract_values,
    find_event_info_warnings,
    normalize_url,
)
from message_api.domain.enums import (
    ConsistencyKind,
    ConsistencyTarget,
    ConsistencyValueType,
    UrlPolicy,
)
from message_api.domain.models import EventInfo

JST = timezone(timedelta(hours=9))
# 2025-05-10 は土曜日
START = datetime(2025, 5, 10, 14, 0, tzinfo=JST)


def _event(**kw: object) -> EventInfo:
    return EventInfo(start_at=START, **kw)  # type: ignore[arg-type]


def _kinds(ws: list) -> list[ConsistencyKind]:
    return [w.kind for w in ws]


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


def test_no_event_info_returns_empty() -> None:
    assert find_event_info_warnings("5月11日 https://a.example/", None) == []


def test_matching_values_have_no_warnings() -> None:
    ev = _event(url="https://example.com/e")
    body = "2025年5月10日14:00 https://example.com/e"
    assert find_event_info_warnings(body, ev) == []


def test_year_omitted_compares_month_day_only() -> None:
    assert find_event_info_warnings("5/10 14時", _event()) == []
    ws = find_event_info_warnings("5/11 14時", _event())
    assert [w.value_type for w in ws] == [ConsistencyValueType.DATE]


def test_different_year_is_mismatch() -> None:
    ws = find_event_info_warnings("2026年5月10日14:00", _event())
    assert len(ws) == 1
    assert ws[0].matched_text == "2026年5月10日"


def test_weekday_match_and_mismatch() -> None:
    assert find_event_info_warnings("5月10日(土) 14:00", _event()) == []
    ws = find_event_info_warnings("5月10日(日) 14:00", _event())
    assert len(ws) == 1
    assert ws[0].kind is ConsistencyKind.MISMATCH
    assert ws[0].matched_text == "5月10日(日)"


def test_am_pm_converted_to_24h() -> None:
    assert find_event_info_warnings("午後2時 5月10日", _event()) == []
    ws = find_event_info_warnings("午前2時 5月10日", _event())
    assert [w.value_type for w in ws] == [ConsistencyValueType.TIME]


def test_minutes_omitted_means_zero() -> None:
    assert find_event_info_warnings("14時 5月10日", _event()) == []
    ws = find_event_info_warnings("14時30分 5月10日", _event())
    assert len(ws) == 1


def test_event_timezone_is_used_as_is() -> None:
    # UTC 05:00 は +09:00 の 14:00。本文は Event_Info のタイムゾーン（+09:00）の値として扱う
    utc_start = datetime(2025, 5, 10, 5, 0, tzinfo=UTC)
    ev = EventInfo(start_at=utc_start.astimezone(JST))
    assert find_event_info_warnings("5月10日14:00", ev) == []
    # UTC の値（05:00）をそのまま書くと不一致
    ws = find_event_info_warnings("5月10日5:00", ev)
    assert [w.value_type for w in ws] == [ConsistencyValueType.TIME]
    assert ws[0].kind is ConsistencyKind.MISMATCH


def test_midnight_crossing_uses_event_timezone_date() -> None:
    ev = EventInfo(start_at=datetime(2025, 5, 10, 0, 30, tzinfo=JST))  # UTC では 5/9
    assert find_event_info_warnings("5月10日0時30分", ev) == []
    assert len(find_event_info_warnings("5月9日0時30分", ev)) == 1


# ---- URL（12.9） ----


def test_url_case_rule() -> None:
    ev = EventInfo(url="https://example.com/Path")
    assert find_event_info_warnings("HTTPS://EXAMPLE.com/Path", ev) == []
    ws = find_event_info_warnings("https://example.com/path", ev)
    # パスの大文字小文字が違うので不一致、かつ Event_Info の URL の記載漏れにもなる
    assert [(w.kind, w.value_type) for w in ws] == [
        (ConsistencyKind.MISMATCH, ConsistencyValueType.URL),
        (ConsistencyKind.MISSING, None),
    ]


def test_normalize_url_keeps_non_host_parts() -> None:
    assert normalize_url("HTTP://User@Ex.COM:8080/A?B#C") == "http://User@ex.com:8080/A?B#C"


# ---- 警告の内容（12.3、12.4、12.5） ----


def test_mismatch_warning_contents_and_all_same_type_values() -> None:
    end = datetime(2025, 5, 10, 16, 0, tzinfo=JST)
    ev = EventInfo(start_at=START, end_at=end)
    body = "開催: 5月12日 14:00"
    ws = find_event_info_warnings(body, ev, target=ConsistencyTarget.DRAFT_MESSAGE)
    assert len(ws) == 1
    w = ws[0]
    assert w.kind is ConsistencyKind.MISMATCH
    assert w.target is ConsistencyTarget.DRAFT_MESSAGE
    assert w.value_type is ConsistencyValueType.DATE
    assert w.matched_text == "5月12日"
    assert (w.start, w.end) == (body.index("5月12日"), body.index("5月12日") + 5)
    assert w.event_field == "starts_at,ends_at"
    assert w.event_values == (START.isoformat(), end.isoformat())


def test_one_warning_per_mismatched_occurrence() -> None:
    ws = find_event_info_warnings("5月11日と5月12日 14:00", _event())
    assert [w.matched_text for w in ws] == ["5月11日", "5月12日"]


def test_no_mismatch_when_event_has_no_same_type_value() -> None:
    ev = EventInfo(event_name="会")  # 日付・時刻・URL なし
    assert find_event_info_warnings("5月11日 14:00 https://a.example/", ev) == []


def test_no_url_mismatch_when_event_has_no_url() -> None:
    ws = find_event_info_warnings("5月10日 https://a.example/", _event())
    assert ws == []


def test_missing_start_when_neither_date_nor_time_present() -> None:
    ws = find_event_info_warnings("お楽しみに", _event())
    assert len(ws) == 1
    w = ws[0]
    assert w.kind is ConsistencyKind.MISSING
    assert w.event_field == "starts_at"
    assert w.event_values == (START.isoformat(),)
    assert w.value_type is None and w.start is None and w.matched_text is None


def test_not_missing_when_only_date_or_only_time_present() -> None:
    assert find_event_info_warnings("5月10日です", _event()) == []
    assert find_event_info_warnings("14時からです", _event()) == []


def test_missing_url() -> None:
    ev = EventInfo(url="https://example.com/e")
    ws = find_event_info_warnings("詳細は後日", ev, target=ConsistencyTarget.CANDIDATE)
    assert len(ws) == 1
    assert ws[0].kind is ConsistencyKind.MISSING
    assert ws[0].event_field == "url"
    assert ws[0].event_values == ("https://example.com/e",)


def test_missing_both_start_and_url_yield_two_warnings() -> None:
    ev = _event(url="https://example.com/e")
    ws = find_event_info_warnings("よろしく", ev)
    assert [w.event_field for w in ws] == ["starts_at", "url"]


def test_extra_items_are_used_for_matching() -> None:
    ev = EventInfo(extra_items=(("受付", "13:30から"), ("申込", "https://a.example/x")))
    assert find_event_info_warnings("13時30分 https://a.example/x", ev) == []
    ws = find_event_info_warnings("13時 https://a.example/y", ev)
    assert {w.value_type for w in ws} == {
        ConsistencyValueType.TIME,
        ConsistencyValueType.URL,
    }
    assert ws[0].event_field == "受付"


def test_extra_item_date_without_year_compares_month_day() -> None:
    ev = EventInfo(extra_items=(("締切", "5月1日"),))
    assert find_event_info_warnings("2025年5月1日", ev) == []
    assert len(find_event_info_warnings("5月2日", ev)) == 1
    # 曜日が確認できない相手とは曜日付きの本文は一致しない
    assert len(find_event_info_warnings("5月1日(木)", ev)) == 1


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


def test_english_weekday_mismatch_is_detected() -> None:
    event = EventInfo(event_name="Party", start_at=datetime(2027, 1, 9, 19, 0, tzinfo=UTC))
    wrong = find_event_info_warnings("Join us on 2027-01-09 (Tue) 19:00", event)
    assert [w.value_type for w in wrong] == [ConsistencyValueType.DATE]
    assert find_event_info_warnings("Join us on 2027-01-09 (Sat) 19:00", event) == []


def test_utc_offset_in_parentheses_is_not_a_time() -> None:
    event = EventInfo(event_name="x", start_at=datetime(2027, 1, 9, 19, 0, tzinfo=JST))
    assert find_event_info_warnings("2027-01-09 (Sat) 19:00 (+09:00)", event) == []
    assert [t.hour for t in extract_values("19:00 (-05:00) UTC-5:00").times] == [19]
    assert [t.hour for t in extract_values("19:00-21:00").times] == [19, 21]


def test_long_s_does_not_crash_weekday_lookup() -> None:
    dates = extract_values("2027-01-09 (ſat)").dates
    assert [d.weekday for d in dates] in ([None], [5])


def test_event_fields_use_openapi_names_and_are_in_step_with_values() -> None:
    event = EventInfo(
        event_name="x",
        start_at=datetime(2027, 1, 9, 19, 0, tzinfo=JST),
        end_at=datetime(2027, 1, 9, 21, 0, tzinfo=JST),
    )
    (warning,) = [
        w
        for w in find_event_info_warnings("2027-01-10 に開催", event)
        if w.kind is ConsistencyKind.MISMATCH
    ]
    assert warning.event_field == "starts_at,ends_at"
    assert warning.event_fields == ("starts_at", "ends_at")
    assert len(warning.event_fields) == len(warning.event_values)
    assert warning.to_dict()["event_fields"] == ["starts_at", "ends_at"]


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


def test_legacy_event_field_names_are_normalized_on_read() -> None:
    from message_api.domain.models import ConsistencyWarning

    legacy = ConsistencyWarning.from_dict(
        {
            "kind": "mismatch",
            "target": "candidate",
            "event_field": "start_at,end_at",
            "event_values": ["a", "b"],
        }
    )
    assert legacy.event_field == "starts_at,ends_at"
    assert legacy.event_fields == ("starts_at", "ends_at")
    stored = ConsistencyWarning.from_dict(
        {
            "kind": "missing",
            "target": "candidate",
            "event_field": "start_at",
            "event_fields": ["start_at"],
            "event_values": ["a"],
        }
    )
    # event_fields が明示されているときは、追加項目のキー（start_at）をそのまま残す
    assert (stored.event_field, stored.event_fields) == ("start_at", ("start_at",))


def test_iso_timestamp_with_negative_offset_yields_no_time() -> None:
    assert extract_values("2027-01-09T19:00:00-05:00").times == ()


@pytest.mark.parametrize(
    ("policy", "expects_missing"),
    [(UrlPolicy.REQUIRED, True), (UrlPolicy.OPTIONAL, False), (UrlPolicy.OMIT, False)],
)
def test_missing_url_warning_follows_url_policy(policy: UrlPolicy, expects_missing: bool) -> None:
    event = EventInfo(event_name="x", url="https://example.com/e")
    warnings = find_event_info_warnings("本文だけ", event, url_policy=policy)
    assert any(w.event_field == "url" for w in warnings) is expects_missing


def test_url_mismatch_is_reported_regardless_of_url_policy() -> None:
    event = EventInfo(event_name="x", url="https://example.com/e")
    warnings = find_event_info_warnings(
        "https://other.example.com/", event, url_policy=UrlPolicy.OMIT
    )
    assert [w.kind for w in warnings] == [ConsistencyKind.MISMATCH]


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


def _related_event(**kw: object) -> EventInfo:
    from message_api.domain.models import RelatedUrl

    related = tuple(kw.pop("related"))  # type: ignore[arg-type]
    assert all(isinstance(r, RelatedUrl) for r in related)
    return EventInfo(event_name="x", related_urls=related, **kw)  # type: ignore[arg-type]


def test_related_url_in_body_is_not_a_mismatch_and_satisfies_missing_url() -> None:
    from message_api.domain.models import RelatedUrl

    event = _related_event(url=_URL_A, related=[RelatedUrl("申込", _URL_B)])
    assert find_event_info_warnings(f"申込はこちら {_URL_B}", event) == []
    assert find_event_info_warnings(f"詳細 {_URL_A}", event) == []


def test_missing_url_lists_every_candidate_when_none_is_written() -> None:
    from message_api.domain.models import RelatedUrl

    event = _related_event(url=_URL_A, related=[RelatedUrl("申込", _URL_B)])
    (warning,) = find_event_info_warnings("URL なし", event)
    assert warning.kind is ConsistencyKind.MISSING
    assert warning.event_fields == ("url", "related_urls")
    assert warning.event_values == (_URL_A, _URL_B)


def test_unlisted_url_is_still_a_mismatch_with_related_urls() -> None:
    from message_api.domain.models import RelatedUrl

    event = _related_event(related=[RelatedUrl("申込", _URL_B)])
    warnings = find_event_info_warnings(f"{_URL_B} {_URL_C}", event)
    assert [(w.kind, w.matched_text) for w in warnings] == [(ConsistencyKind.MISMATCH, _URL_C)]


def test_primary_related_urls_are_the_only_required_ones() -> None:
    from message_api.domain.models import RelatedUrl

    event = _related_event(
        url=_URL_A,
        related=[RelatedUrl("申込", _URL_B, primary=True), RelatedUrl("公式", _URL_C)],
    )
    assert find_event_info_warnings(_URL_B, event) == []
    (warning,) = find_event_info_warnings(f"{_URL_A} {_URL_C}", event)
    assert (warning.event_field, warning.event_values) == ("related_urls", (_URL_B,))


def test_related_urls_follow_url_policy() -> None:
    from message_api.domain.models import RelatedUrl

    event = _related_event(related=[RelatedUrl("申込", _URL_B, primary=True)])
    assert find_event_info_warnings("なし", event, url_policy=UrlPolicy.OPTIONAL) == []


def test_offset_after_seconds_with_space_separator_is_not_a_time() -> None:
    assert [t.hour for t in extract_values("2027-01-09 19:00:00-05:00").times] == []
    assert [t.hour for t in extract_values("19:00 (－０５：００)").times] == [19]


def test_time_range_with_seconds_keeps_its_end_time() -> None:
    assert [t.hour for t in extract_values("19:00:00-21:00").times] == [21]
    assert [t.hour for t in extract_values("2027-01-09 19:00:00-05:00").times] == []


def test_context_texts_are_allowed_candidates_for_dates_and_urls() -> None:
    event = EventInfo(event_name="x", start_at=START)
    body = "申込は 3月1日 まで。詳細 https://example.com/extra"
    assert find_event_info_warnings(body, event)  # 候補がなければ不一致
    context = (("content_instruction", "締切は3月1日。補足 https://example.com/extra"),)
    mismatches = [
        w
        for w in find_event_info_warnings(body, event, context_texts=context)
        if w.kind is ConsistencyKind.MISMATCH
    ]
    assert mismatches == []


def test_context_text_values_appear_in_mismatch_fields() -> None:
    event = EventInfo(event_name="x", start_at=START)
    context = (("content_instruction", "締切は3月1日"),)
    (warning,) = [
        w
        for w in find_event_info_warnings("4月1日に開催", event, context_texts=context)
        if w.kind is ConsistencyKind.MISMATCH
    ]
    assert "content_instruction" in warning.event_fields


# ---- 新しい構造の照合（find_consistency_warnings。根拠は Event の日時と ReferenceText） ----

from message_api.domain.consistency import (  # noqa: E402
    ReferenceText,
    find_consistency_warnings,
    has_datetime_mismatch,
)

_JST = timezone(timedelta(hours=9))
_START = datetime(2026, 5, 10, 19, 0, tzinfo=_JST)  # 日曜


def test_reference_no_basis_means_no_warning() -> None:
    assert find_consistency_warnings("5月11日 20時 https://a.example/", (None, None), []) == []


def test_reference_event_start_matches_notations() -> None:
    body = "5月10日(日) 19時から。5/10 午後7:00"
    assert find_consistency_warnings(body, (_START, None), []) == []


def test_reference_wrong_weekday_is_mismatch_with_sources() -> None:
    warnings = find_consistency_warnings("5月10日(月)に開催", (_START, None), [])
    assert len(warnings) == 1
    w = warnings[0]
    assert w.value_type is ConsistencyValueType.DATE
    assert w.matched_text == "5月10日(月)"
    assert w.sources == ("event.starts_at",)
    assert w.expected_values == ("2026-05-10 (日) 19:00 (+09:00)",)
    assert w.target is ConsistencyTarget.CANDIDATE
    assert w.message is not None and "Event の開始日時" in w.message
    assert has_datetime_mismatch(warnings)


def test_reference_text_values_are_also_basis() -> None:
    refs = [
        ReferenceText("info:締切", "2026-05-03"),
        ReferenceText("document:概要", "受付は 10:30 から https://a.example/x"),
    ]
    assert (
        find_consistency_warnings(
            "5/3 に締切、10時30分から受付 https://A.example/x", (None, None), refs
        )
        == []
    )
    warnings = find_consistency_warnings("5/4 に締切、11時から受付", (None, None), refs)
    assert [w.value_type for w in warnings] == [
        ConsistencyValueType.DATE,
        ConsistencyValueType.TIME,
    ]
    assert warnings[0].sources == ("info:締切",)
    assert warnings[1].sources == ("document:概要",)


def test_reference_url_mismatch_is_not_datetime_mismatch() -> None:
    refs = [ReferenceText("info:URL", "https://a.example/x")]
    warnings = find_consistency_warnings("https://b.example/y", (None, None), refs)
    assert [w.value_type for w in warnings] == [ConsistencyValueType.URL]
    assert not has_datetime_mismatch(warnings)


def test_reference_missing_values_are_never_reported() -> None:
    refs = [ReferenceText("instruction", "5月10日 19時 https://a.example/")]
    assert find_consistency_warnings("お知らせです", (_START, None), refs) == []


def test_reference_draft_target_wording() -> None:
    warnings = find_consistency_warnings(
        "5月11日", (_START, None), [], target=ConsistencyTarget.DRAFT_MESSAGE
    )
    assert warnings[0].target is ConsistencyTarget.DRAFT_MESSAGE
    assert warnings[0].message is not None and warnings[0].message.startswith("下書きの日付")


def test_reference_warning_round_trips_through_dict() -> None:
    from message_api.domain.models import ConsistencyWarning

    w = find_consistency_warnings(
        "5月11日", (_START, None), [ReferenceText("instruction", "5/10")]
    )[0]
    assert ConsistencyWarning.from_dict(w.to_dict()) == w
