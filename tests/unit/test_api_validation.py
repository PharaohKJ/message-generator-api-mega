"""生成・校正・再生成のリクエスト検証の単体テスト（要件 3、4、5、6、9、10、14、15、17、20）。"""

from __future__ import annotations

import copy
from datetime import timedelta
from typing import Any

import pytest

from message_api.api.validation import (
    ValidationContext,
    validate_generation_request,
    validate_regeneration_request,
)
from message_api.domain.enums import (
    DeliveryMode,
    ErrorCode,
    GenerationMode,
    MessageType,
    ProofreadLevel,
)
from message_api.domain.errors import ApiError

CTX = ValidationContext.of(
    ["X", "Instagram", "Facebook"],
    {"tone": ["casual", "formal"], "output_language": ["ja", "en"]},
)


def gen_body(**overrides: Any) -> dict[str, Any]:
    """generate の最小の正しい本文。"""
    body: dict[str, Any] = {
        "generation_mode": "generate",
        "owner_id": "owner-1",
        "idempotency_key": "key-1",
        "platform": "X",
        "event_info": {"event_name": "勉強会"},
    }
    body.update(overrides)
    return body


def regen_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "owner_id": "owner-1",
        "idempotency_key": "key-2",
        "additional_instruction": "もっと短く",
    }
    body.update(overrides)
    return body


def fields_of(exc: ApiError) -> dict[str, Any]:
    """問題の項目名から ErrorItem への対応。"""
    return {item.field: item for item in exc.error.errors}


def fail_gen(body: Any) -> ApiError:
    with pytest.raises(ApiError) as info:
        validate_generation_request(body, CTX)
    return info.value


# ---- 既定値と正常系 ----


def test_generate_defaults() -> None:
    req = validate_generation_request(gen_body(), CTX)
    assert req.generation_mode is GenerationMode.GENERATE
    assert req.message_type is MessageType.SNS_POST  # 要件 20.2
    assert req.delivery_mode is DeliveryMode.SYNC  # 要件 17.1
    assert req.candidate_count == 3  # 要件 3.6
    assert req.proofread_level is None
    assert req.reference_messages == ()
    assert req.event_info is not None
    assert req.event_info.event_name == "勉強会"


def test_proofread_defaults_to_standard_and_has_no_candidate_count() -> None:
    body = {
        "generation_mode": "proofread",
        "owner_id": "o",
        "idempotency_key": "k",
        "platform": "Facebook",
        "draft_message": "下書き",
        "candidate_count": 99,  # proofread では候補数を無視する（要件 5.1）
    }
    req = validate_generation_request(body, CTX)
    assert req.proofread_level is ProofreadLevel.STANDARD  # 要件 5.7
    assert req.candidate_count is None


def test_from_bullets_without_event_info_is_valid() -> None:
    body = gen_body(generation_mode="from_bullets", bullet_points=["a", "b"])
    del body["event_info"]
    req = validate_generation_request(body, CTX)
    assert req.bullet_points == ("a", "b")
    assert req.event_info is None


def test_full_event_info_is_converted() -> None:
    body = gen_body(
        event_info={
            "event_ref": "ev-1",
            "event_name": "勉強会",
            "starts_at": "2025-05-10T14:00:00+09:00",
            "ends_at": "2025-05-10T16:00:00Z",
            "venue": "東京",
            "summary": "概要",
            "url": "https://example.com/e",
            "audience": "全員",
            "organizer": "主催",
            "extra_fields": [{"key": "定員", "value": "30"}],
        }
    )
    info = validate_generation_request(body, CTX).event_info
    assert info is not None
    assert info.start_at is not None and info.start_at.utcoffset() == timedelta(hours=9)
    assert info.end_at is not None and info.end_at.utcoffset() == timedelta(0)
    assert info.extra_items == (("定員", "30"),)


def test_null_is_treated_as_omitted() -> None:
    req = validate_generation_request(
        gen_body(message_type=None, delivery_mode=None, candidate_count=None), CTX
    )
    assert req.message_type is MessageType.SNS_POST
    assert req.candidate_count == 3


def test_style_overrides_and_references_are_kept() -> None:
    body = gen_body(
        style_parameters={"tone": "casual", "hashtag_count": 0},
        reference_messages=[{"candidate_id": "c1"}, {"body": "過去の投稿"}],
        style_instruction="やわらかく",
    )
    req = validate_generation_request(body, CTX)
    assert req.style_overrides.to_mapping() == {"tone": "casual", "hashtag_count": 0}
    assert [(r.candidate_id, r.body) for r in req.reference_messages] == [
        ("c1", None),
        (None, "過去の投稿"),
    ]


# ---- 必須・型・範囲 ----


def test_non_object_body_is_invalid() -> None:
    err = fail_gen(["x"])
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert "body" in fields_of(err)


@pytest.mark.parametrize("key", ["generation_mode", "owner_id", "idempotency_key", "platform"])
def test_required_fields_missing(key: str) -> None:
    body = gen_body()
    del body[key]
    err = fail_gen(body)
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert key in fields_of(err)


def test_type_mismatch_is_invalid_request() -> None:
    err = fail_gen(gen_body(owner_id=123, candidate_count="3", bullet_points="a"))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert set(fields_of(err)) == {"owner_id", "candidate_count", "bullet_points"}


def test_bool_is_not_an_integer() -> None:
    err = fail_gen(gen_body(candidate_count=True))
    assert "candidate_count" in fields_of(err)


@pytest.mark.parametrize(
    ("key", "limit", "min_len"),
    [
        ("owner_id", 128, 1),
        ("idempotency_key", 255, 1),
        ("correlation_id", 128, 1),
        ("style_preset_id", 128, 1),
        ("style_instruction", 500, 0),
    ],
)
def test_string_length_boundaries(key: str, limit: int, min_len: int) -> None:
    validate_generation_request(gen_body(**{key: "a" * limit}), CTX)
    assert key in fields_of(fail_gen(gen_body(**{key: "a" * (limit + 1)})))
    if min_len:
        assert key in fields_of(fail_gen(gen_body(**{key: ""})))
    else:
        validate_generation_request(gen_body(**{key: ""}), CTX)


def test_length_is_counted_in_code_points() -> None:
    # 絵文字 1 つは UTF-16 では 2 単位だが、コードポイントでは 1 文字（要件 14.10）
    validate_generation_request(gen_body(owner_id="😀" * 128), CTX)
    assert "owner_id" in fields_of(fail_gen(gen_body(owner_id="😀" * 129)))
    # 結合文字を含む文字列もコードポイントの数で数える
    validate_generation_request(gen_body(owner_id="e\u0301" * 64), CTX)
    assert "owner_id" in fields_of(fail_gen(gen_body(owner_id="e\u0301" * 65)))


@pytest.mark.parametrize("count", [1, 5])
def test_candidate_count_boundaries_valid(count: int) -> None:
    assert (
        validate_generation_request(gen_body(candidate_count=count), CTX).candidate_count == count
    )


@pytest.mark.parametrize("count", [0, 6, -1, 2.5])
def test_candidate_count_out_of_range(count: Any) -> None:
    err = fail_gen(gen_body(candidate_count=count))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert "candidate_count" in fields_of(err)


# ---- Generation_Mode ごとの必須項目 ----


def test_generate_requires_event_info() -> None:
    body = gen_body()
    del body["event_info"]
    assert "event_info" in fields_of(fail_gen(body))


@pytest.mark.parametrize("name", [None, "", "   ", "\u3000\n"])
def test_generate_event_name_missing_or_blank(name: Any) -> None:
    err = fail_gen(gen_body(event_info={"event_name": name}))
    assert "event_info.event_name" in fields_of(err)


def test_from_bullets_requires_bullet_points() -> None:
    err = fail_gen(gen_body(generation_mode="from_bullets"))
    assert "bullet_points" in fields_of(err)


def test_proofread_requires_draft_message() -> None:
    body = gen_body(generation_mode="proofread")
    assert "draft_message" in fields_of(fail_gen(body))
    err = fail_gen(gen_body(generation_mode="proofread", draft_message=""))
    assert "draft_message" in fields_of(err)  # 要件 5.12


def test_draft_message_boundaries() -> None:
    base = gen_body(generation_mode="proofread")
    validate_generation_request({**base, "draft_message": "あ" * 5000}, CTX)
    assert "draft_message" in fields_of(fail_gen({**base, "draft_message": "あ" * 5001}))


# ---- Bullet_Points ----


def test_bullet_points_count_boundaries() -> None:
    base = gen_body(generation_mode="from_bullets")
    validate_generation_request({**base, "bullet_points": ["a"] * 20}, CTX)
    assert "bullet_points" in fields_of(fail_gen({**base, "bullet_points": ["a"] * 21}))
    assert "bullet_points" in fields_of(fail_gen({**base, "bullet_points": []}))


def test_bullet_point_items() -> None:
    base = gen_body(generation_mode="from_bullets")
    validate_generation_request({**base, "bullet_points": ["あ" * 200]}, CTX)
    err = fail_gen({**base, "bullet_points": ["ok", "", "  \u3000", "あ" * 201, 5]})
    assert set(fields_of(err)) == {
        "bullet_points[1]",
        "bullet_points[2]",
        "bullet_points[3]",
        "bullet_points[4]",
    }
    assert "2 番目" in fields_of(err)["bullet_points[1]"].reason  # 先頭 1 起点の番号も示す


# ---- Event_Info ----


@pytest.mark.parametrize(
    ("key", "limit"),
    [
        ("event_ref", 100),
        ("event_name", 200),
        ("venue", 500),
        ("summary", 5000),
        ("audience", 500),
        ("organizer", 200),
    ],
)
def test_event_info_limits(key: str, limit: int) -> None:
    def info(n: int) -> dict[str, Any]:
        return {"event_name": "x", key: ("あ" * n) if key != "event_name" else "あ" * n}

    validate_generation_request(gen_body(event_info=info(limit)), CTX)
    err = fail_gen(gen_body(event_info=info(limit + 1)))
    assert f"event_info.{key}" in fields_of(err)


def test_event_info_url_limit_and_form() -> None:
    ok = "https://example.com/" + "a" * (2048 - len("https://example.com/"))
    validate_generation_request(gen_body(event_info={"event_name": "x", "url": ok}), CTX)
    err = fail_gen(gen_body(event_info={"event_name": "x", "url": ok + "a"}))
    assert "event_info.url" in fields_of(err)


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "example.com",
        "/path",
        "https://",
        "http://exa mple.com",
        "javascript:x",
    ],
)
def test_event_info_url_must_be_absolute_http(url: str) -> None:
    err = fail_gen(gen_body(event_info={"event_name": "x", "url": url}))
    assert "event_info.url" in fields_of(err)


def test_event_info_url_accepts_http_and_uppercase_scheme() -> None:
    for url in ["http://example.com", "HTTPS://Example.com/a?b=1"]:
        validate_generation_request(gen_body(event_info={"event_name": "x", "url": url}), CTX)


@pytest.mark.parametrize(
    "value",
    ["2025-05-10T14:00:00", "2025-05-10", "2025/05/10 14:00", "not-a-date", "2025-13-01T00:00:00Z"],
)
def test_event_info_datetime_must_have_timezone_and_be_valid(value: str) -> None:
    err = fail_gen(gen_body(event_info={"event_name": "x", "starts_at": value}))
    assert "event_info.starts_at" in fields_of(err)


def test_event_info_datetime_accepts_variants() -> None:
    for value in [
        "2025-05-10T14:00Z",
        "2025-05-10T14:00:00.123456789+09:00",
        "2025-05-10t14:00:00z",
    ]:
        validate_generation_request(
            gen_body(event_info={"event_name": "x", "starts_at": value}), CTX
        )


def test_event_info_end_before_start_is_invalid_but_equal_is_ok() -> None:
    same = {
        "event_name": "x",
        "starts_at": "2025-05-10T14:00:00+09:00",
        "ends_at": "2025-05-10T05:00:00Z",
    }
    validate_generation_request(gen_body(event_info=same), CTX)  # 同時刻
    before = {**same, "ends_at": "2025-05-10T04:59:59Z"}
    assert "event_info.ends_at" in fields_of(fail_gen(gen_body(event_info=before)))


def test_event_info_extra_fields() -> None:
    ok = [{"key": "k" * 100, "value": "v" * 500}] * 20
    validate_generation_request(gen_body(event_info={"event_name": "x", "extra_fields": ok}), CTX)
    too_many = [{"key": "k", "value": "v"}] * 21
    err = fail_gen(gen_body(event_info={"event_name": "x", "extra_fields": too_many}))
    assert "event_info.extra_fields" in fields_of(err)
    bad = [
        {"key": "", "value": "v"},
        {"key": "k" * 101, "value": "v"},
        {"key": "k", "value": "v" * 501},
        {"key": "k"},
        "x",
    ]
    err = fail_gen(gen_body(event_info={"event_name": "x", "extra_fields": bad}))
    assert set(fields_of(err)) == {
        "event_info.extra_fields[0].key",
        "event_info.extra_fields[1].key",
        "event_info.extra_fields[2].value",
        "event_info.extra_fields[3].value",
        "event_info.extra_fields[4]",
    }


# ---- Reference_Message ----


def test_reference_messages_count_and_body_limits() -> None:
    refs5 = [{"body": "a"}] * 5
    assert (
        len(validate_generation_request(gen_body(reference_messages=refs5), CTX).reference_messages)
        == 5
    )
    assert "reference_messages" in fields_of(
        fail_gen(gen_body(reference_messages=refs5 + [{"body": "a"}]))
    )
    validate_generation_request(gen_body(reference_messages=[{"body": "あ" * 5000}]), CTX)
    err = fail_gen(gen_body(reference_messages=[{"body": "あ" * 5001}, {"body": ""}]))
    assert set(fields_of(err)) == {"reference_messages[0].body", "reference_messages[1].body"}


def test_reference_message_needs_exactly_one_of_id_or_body() -> None:
    err = fail_gen(gen_body(reference_messages=[{}, {"candidate_id": "c", "body": "b"}, "x"]))
    assert set(fields_of(err)) == {
        "reference_messages[0]",
        "reference_messages[1]",
        "reference_messages[2]",
    }


# ---- 未対応の値 ----


def test_unsupported_message_type() -> None:
    err = fail_gen(gen_body(message_type="email"))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE  # 要件 20.3
    item = fields_of(err)["message_type"]
    assert item.supported_values == ("sns_post",)
    assert not err.error.retryable
    # 大文字小文字の違いも未対応として扱う
    assert (
        fail_gen(gen_body(message_type="SNS_POST")).error.error_code is ErrorCode.UNSUPPORTED_VALUE
    )


def test_unsupported_generation_mode_and_proofread_level() -> None:
    err = fail_gen(gen_body(generation_mode="translate"))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert fields_of(err)["generation_mode"].supported_values == (
        "generate",
        "from_bullets",
        "proofread",
    )
    err = fail_gen(gen_body(generation_mode="proofread", draft_message="x", proofread_level="max"))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE  # 要件 5.11
    assert fields_of(err)["proofread_level"].supported_values == ("minimal", "standard", "rewrite")


def test_unsupported_platform_lists_platforms() -> None:
    err = fail_gen(gen_body(platform="Mastodon"))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert fields_of(err)["platform"].supported_values == ("X", "Instagram", "Facebook")


def test_unsupported_style_values() -> None:
    err = fail_gen(gen_body(style_parameters={"tone": "angry", "hashtag_count": -1}))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE  # 要件 6.11
    items = fields_of(err)
    assert items["style_parameters.tone"].supported_values == ("casual", "formal")
    assert "style_parameters.hashtag_count" in items
    # 選択肢を持たない項目は検査しない
    validate_generation_request(gen_body(style_parameters={"length": "なんでも"}), CTX)


@pytest.mark.parametrize("value", ["callback", "pubsub", "unknown", 1])
def test_unsupported_delivery_mode(value: Any) -> None:
    err = fail_gen(gen_body(delivery_mode=value))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_DELIVERY_MODE  # 要件 17.2
    assert not err.error.retryable
    assert fields_of(err)["delivery_mode"].supported_values == ("sync",)


def test_delivery_mode_sync_is_accepted() -> None:
    req = validate_generation_request(gen_body(delivery_mode="sync"), CTX)
    assert req.delivery_mode is DeliveryMode.SYNC


# ---- 集約と優先順位 ----


def test_multiple_problems_are_aggregated_in_one_response() -> None:
    err = fail_gen(gen_body(owner_id="", idempotency_key=None, candidate_count=9))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert set(fields_of(err)) == {"owner_id", "idempotency_key", "candidate_count"}
    assert all(item.error_code is None for item in err.error.errors)


def test_two_unsupported_values_of_same_code_keep_that_code() -> None:
    err = fail_gen(gen_body(message_type="email", platform="Mastodon"))
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert set(fields_of(err)) == {"message_type", "platform"}


def test_mixed_codes_return_invalid_request_with_all_problems() -> None:
    err = fail_gen(gen_body(owner_id="", platform="Mastodon", delivery_mode="callback"))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST  # 要件 14.2
    items = fields_of(err)
    assert set(items) == {"owner_id", "platform", "delivery_mode"}
    assert items["owner_id"].error_code is None
    assert items["platform"].error_code is ErrorCode.UNSUPPORTED_VALUE
    assert items["platform"].supported_values == ("X", "Instagram", "Facebook")
    assert items["delivery_mode"].error_code is ErrorCode.UNSUPPORTED_DELIVERY_MODE
    assert items["delivery_mode"].supported_values == ("sync",)


def test_unsupported_value_and_delivery_mode_without_invalid_request_is_also_invalid_request() -> (
    None
):
    err = fail_gen(gen_body(platform="Mastodon", delivery_mode="pubsub"))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert len(err.error.errors) == 2


def test_validation_does_not_mutate_input() -> None:
    body = gen_body(bullet_points=["a"], style_parameters={"tone": "casual"})
    snapshot = copy.deepcopy(body)
    validate_generation_request(body, CTX)
    assert body == snapshot


# ---- 再生成 ----


def test_regeneration_minimal() -> None:
    req = validate_regeneration_request(regen_body(), CTX)
    assert req.additional_instruction == "もっと短く"
    assert req.delivery_mode is DeliveryMode.SYNC
    assert req.reference_messages is None  # 省略は引き継ぎ（要件 10.3）
    assert req.candidate_count is None
    assert req.candidate_id is None


def test_regeneration_empty_reference_list_replaces() -> None:
    req = validate_regeneration_request(regen_body(reference_messages=[]), CTX)
    assert req.reference_messages == ()


def test_regeneration_additional_instruction_boundaries() -> None:
    validate_regeneration_request(regen_body(additional_instruction="あ" * 500), CTX)
    for bad in ["あ" * 501, "", None]:
        err = _fail_regen(regen_body(additional_instruction=bad))
        assert "additional_instruction" in fields_of(err)


def _fail_regen(body: Any) -> ApiError:
    with pytest.raises(ApiError) as info:
        validate_regeneration_request(body, CTX)
    return info.value


def test_regeneration_required_and_aggregated() -> None:
    err = _fail_regen({"candidate_count": 0})
    assert set(fields_of(err)) == {
        "owner_id",
        "idempotency_key",
        "additional_instruction",
        "candidate_count",
    }


def test_regeneration_delivery_mode_and_style() -> None:
    err = _fail_regen(regen_body(delivery_mode="callback", style_parameters={"tone": "angry"}))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST  # 異なるコードが混在
    assert len(err.error.errors) == 2
    req = validate_regeneration_request(
        regen_body(candidate_id="c1", candidate_count=2, style_parameters={"tone": "formal"}), CTX
    )
    assert req.candidate_id == "c1"
    assert req.candidate_count == 2
    assert req.style_overrides.tone == "formal"


def test_include_event_url_defaults_to_required_and_accepts_each_value() -> None:
    from message_api.domain.enums import UrlPolicy

    assert validate_generation_request(gen_body(), CTX).include_event_url is UrlPolicy.REQUIRED
    for value in ("required", "optional", "omit"):
        req = validate_generation_request(gen_body(include_event_url=value), CTX)
        assert req.include_event_url is UrlPolicy(value)


def test_include_event_url_rejects_unknown_value_and_wrong_type() -> None:
    unknown = fields_of(fail_gen(gen_body(include_event_url="always")))["include_event_url"]
    assert unknown.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert unknown.supported_values == ("required", "optional", "omit")
    wrong_type = fields_of(fail_gen(gen_body(include_event_url=1)))["include_event_url"]
    assert wrong_type.error_code is None


def test_related_urls_are_converted() -> None:
    body = gen_body(
        event_info={
            "event_name": "勉強会",
            "related_urls": [
                {"label": "公式", "url": "https://example.com/"},
                {"label": "申込", "url": "https://example.com/e", "primary": True},
            ],
        }
    )
    info = validate_generation_request(body, CTX).event_info
    assert info is not None
    assert [(r.label, r.url, r.primary) for r in info.related_urls] == [
        ("公式", "https://example.com/", False),
        ("申込", "https://example.com/e", True),
    ]


@pytest.mark.parametrize(
    ("related", "field"),
    [
        ("x", "event_info.related_urls"),
        ([1], "event_info.related_urls[0]"),
        ([{"url": "https://e.com"}], "event_info.related_urls[0].label"),
        ([{"label": "", "url": "https://e.com"}], "event_info.related_urls[0].label"),
        ([{"label": "a"}], "event_info.related_urls[0].url"),
        ([{"label": "a", "url": "ftp://e.com"}], "event_info.related_urls[0].url"),
        (
            [{"label": "a", "url": "https://e.com", "primary": "yes"}],
            "event_info.related_urls[0].primary",
        ),
        (
            [{"label": "a", "url": "https://e.com"}] * 21,
            "event_info.related_urls",
        ),
    ],
)
def test_invalid_related_urls_are_rejected(related: Any, field: str) -> None:
    body = gen_body(event_info={"event_name": "勉強会", "related_urls": related})
    assert field in fields_of(fail_gen(body))


def test_schedule_tentative_defaults_to_false_and_is_read() -> None:
    def tentative(**extra: Any) -> bool:
        info = validate_generation_request(
            gen_body(event_info={"event_name": "勉強会", **extra}), CTX
        ).event_info
        assert info is not None
        return info.schedule_tentative

    assert tentative() is False
    assert tentative(schedule_tentative=True) is True
    assert tentative(schedule_tentative=None) is False


def test_schedule_tentative_must_be_boolean() -> None:
    body = gen_body(event_info={"event_name": "勉強会", "schedule_tentative": "true"})
    assert "event_info.schedule_tentative" in fields_of(fail_gen(body))


def test_content_instruction_is_read_for_generate_and_from_bullets() -> None:
    assert validate_generation_request(gen_body(), CTX).content_instruction is None
    req = validate_generation_request(gen_body(content_instruction="登壇者を募集する"), CTX)
    assert req.content_instruction == "登壇者を募集する"
    bullets = gen_body(
        generation_mode="from_bullets", bullet_points=["a"], content_instruction="締切の案内"
    )
    assert validate_generation_request(bullets, CTX).content_instruction == "締切の案内"


def test_content_instruction_length_and_type_are_checked() -> None:
    assert (
        validate_generation_request(
            gen_body(content_instruction="あ" * 1000), CTX
        ).content_instruction
        == "あ" * 1000
    )
    assert "content_instruction" in fields_of(fail_gen(gen_body(content_instruction="あ" * 1001)))
    assert "content_instruction" in fields_of(fail_gen(gen_body(content_instruction=1)))


def test_content_instruction_is_rejected_for_proofread() -> None:
    body = {
        "generation_mode": "proofread",
        "owner_id": "o",
        "idempotency_key": "k",
        "platform": "Facebook",
        "draft_message": "下書き",
        "content_instruction": "案内",
    }
    assert "content_instruction" in fields_of(fail_gen(body))


def test_fixed_hashtags_are_normalized_and_deduplicated() -> None:
    req = validate_generation_request(
        gen_body(fixed_hashtags=["BuriKaigi", "#buriKaigi", "＃懇親会", " #富山 "]), CTX
    )
    assert req.fixed_hashtags == ("#BuriKaigi", "#懇親会", "#富山")
    assert validate_generation_request(gen_body(), CTX).fixed_hashtags == ()


@pytest.mark.parametrize(
    ("value", "field"),
    [
        ("x", "fixed_hashtags"),
        ([1], "fixed_hashtags[0]"),
        (["a b"], "fixed_hashtags[0]"),
        (["#"], "fixed_hashtags[0]"),
        ([""], "fixed_hashtags[0]"),
        (["a" * 101], "fixed_hashtags[0]"),
        ([f"t{i}" for i in range(11)], "fixed_hashtags"),
    ],
)
def test_invalid_fixed_hashtags_are_rejected(value: Any, field: str) -> None:
    assert field in fields_of(fail_gen(gen_body(fixed_hashtags=value)))


def test_allow_additional_hashtags_and_reserved_length() -> None:
    req = validate_generation_request(gen_body(), CTX)
    assert (req.allow_additional_hashtags, req.reserved_length) == (False, 0)
    req = validate_generation_request(
        gen_body(allow_additional_hashtags=True, reserved_length=50), CTX
    )
    assert (req.allow_additional_hashtags, req.reserved_length) == (True, 50)
    errors = fields_of(fail_gen(gen_body(allow_additional_hashtags="y", reserved_length=-1)))
    assert {"allow_additional_hashtags", "reserved_length"} <= set(errors)


def test_project_context_is_converted() -> None:
    body = gen_body(
        project_context={
            "name": "BuriKaigi",
            "description": "富山のカンファレンス",
            "related_urls": [{"label": "公式", "url": "https://example.com/"}],
            "hashtags": ["BuriKaigi", "#富山"],
        }
    )
    project = validate_generation_request(body, CTX).project_context
    assert project is not None
    assert (project.name, project.description) == ("BuriKaigi", "富山のカンファレンス")
    assert [(r.label, r.url) for r in project.related_urls] == [("公式", "https://example.com/")]
    assert project.hashtags == ("#BuriKaigi", "#富山")


def test_project_context_is_optional_and_may_be_empty() -> None:
    assert validate_generation_request(gen_body(), CTX).project_context is None
    empty = validate_generation_request(gen_body(project_context={}), CTX).project_context
    assert empty is not None and empty.name is None and empty.related_urls == ()


@pytest.mark.parametrize(
    ("value", "field"),
    [
        ("x", "project_context"),
        ({"name": 1}, "project_context.name"),
        ({"name": "あ" * 201}, "project_context.name"),
        ({"description": "あ" * 5001}, "project_context.description"),
        ({"related_urls": [{"label": "a"}]}, "project_context.related_urls[0].url"),
        ({"hashtags": ["a b"]}, "project_context.hashtags[0]"),
        ({"hashtags": "x"}, "project_context.hashtags"),
    ],
)
def test_invalid_project_context_is_rejected(value: Any, field: str) -> None:
    assert field in fields_of(fail_gen(gen_body(project_context=value)))
