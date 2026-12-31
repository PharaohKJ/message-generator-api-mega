"""生成・校正・再生成のリクエスト本文の検証の単体テスト。"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from message_api.api.validation import (
    ValidationContext,
    validate_generation_request,
    validate_regeneration_request,
)
from message_api.domain.enums import ErrorCode, GenerationMode, ProofreadLevel
from message_api.domain.errors import ApiError

CTX = ValidationContext.of(
    ["x", "instagram"],
    {"tone": ["casual", "formal"], "output_language": ["ja", "en"]},
)


def gen_body(**overrides: Any) -> dict[str, Any]:
    """generate の最小の正しい本文。"""
    return {"instruction": "開催を告知する", **overrides}


def fields_of(exc: ApiError) -> dict[str, Any]:
    return {item.field: item for item in exc.error.errors}


def fail_gen(body: Any) -> ApiError:
    with pytest.raises(ApiError) as info:
        validate_generation_request(body, CTX)
    return info.value


def fail_regen(body: Any) -> ApiError:
    with pytest.raises(ApiError) as info:
        validate_regeneration_request(body, CTX)
    return info.value


# ---- 既定値と正常系 ----


def test_generate_defaults() -> None:
    req = validate_generation_request(gen_body(), CTX)
    assert req.generation_mode is GenerationMode.GENERATE
    assert (req.platform, req.candidate_count) == ("x", 3)
    assert req.instruction == "開催を告知する"
    assert req.event_id is None and req.max_length is None
    assert req.proofread_level is None and req.reference_messages == ()


def test_bullet_points_select_from_bullets() -> None:
    req = validate_generation_request(gen_body(bullet_points=["a", "b"], candidate_count=5), CTX)
    assert req.generation_mode is GenerationMode.FROM_BULLETS
    assert req.bullet_points == ("a", "b") and req.candidate_count == 5


def test_draft_message_selects_proofread_and_instruction_is_optional() -> None:
    req = validate_generation_request({"draft_message": "下書き"}, CTX)
    assert req.generation_mode is GenerationMode.PROOFREAD
    assert req.proofread_level is ProofreadLevel.STANDARD
    assert req.candidate_count is None and req.instruction is None
    with_policy = validate_generation_request(
        {"draft_message": "下書き", "instruction": "語尾は変えない", "proofread_level": "minimal"},
        CTX,
    )
    assert with_policy.instruction == "語尾は変えない"
    assert with_policy.proofread_level is ProofreadLevel.MINIMAL


def test_candidate_count_is_ignored_for_proofread() -> None:
    req = validate_generation_request({"draft_message": "x", "candidate_count": 4}, CTX)
    assert req.candidate_count is None


def test_all_optional_fields_are_kept() -> None:
    req = validate_generation_request(
        gen_body(
            event_id="evt_1",
            platform="instagram",
            style_preset_id="casual",
            style_parameters={"tone": "formal", "hashtag_count": 0},
            max_length=100,
            correlation_id="corr-1",
            reference_messages=[{"candidate_id": "c1"}, {"body": "手本"}],
        ),
        CTX,
    )
    assert (req.event_id, req.platform, req.max_length) == ("evt_1", "instagram", 100)
    assert req.style_preset_id == "casual" and req.correlation_id == "corr-1"
    assert req.style_overrides.tone == "formal" and req.style_overrides.hashtag_count == 0
    assert [(r.candidate_id, r.body) for r in req.reference_messages] == [
        ("c1", None),
        (None, "手本"),
    ]


def test_null_is_treated_as_omitted() -> None:
    req = validate_generation_request(
        gen_body(event_id=None, platform=None, max_length=None, style_parameters=None), CTX
    )
    assert req.platform == "x" and req.event_id is None


def test_validation_does_not_mutate_input() -> None:
    body = gen_body(bullet_points=["a"], reference_messages=[{"body": "x"}])
    before = copy.deepcopy(body)
    validate_generation_request(body, CTX)
    assert body == before


# ---- 問題の検出 ----


def test_non_object_body_is_invalid() -> None:
    for body in ([], "x", 1, None):
        err = fail_gen(body)
        assert err.error.error_code is ErrorCode.INVALID_REQUEST
        assert "body" in fields_of(err)


def test_instruction_is_required_except_for_proofread() -> None:
    assert "instruction" in fields_of(fail_gen({}))
    assert "instruction" in fields_of(fail_gen({"bullet_points": ["a"]}))
    assert "instruction" in fields_of(fail_gen(gen_body(instruction="   ")))


@pytest.mark.parametrize("length,ok", [(2000, True), (2001, False)])
def test_instruction_length_is_counted_in_code_points(length: int, ok: bool) -> None:
    body = gen_body(instruction="あ" * length)
    if ok:
        validate_generation_request(body, CTX)
    else:
        assert "instruction" in fields_of(fail_gen(body))


@pytest.mark.parametrize("count", [1, 5])
def test_candidate_count_boundaries_valid(count: int) -> None:
    assert (
        validate_generation_request(gen_body(candidate_count=count), CTX).candidate_count == count
    )


@pytest.mark.parametrize("count", [0, 6, -1, 2.5, True, "3"])
def test_candidate_count_out_of_range(count: Any) -> None:
    assert "candidate_count" in fields_of(fail_gen(gen_body(candidate_count=count)))


@pytest.mark.parametrize("value", [0, -1, 1.5, True, "10"])
def test_max_length_must_be_a_positive_integer(value: Any) -> None:
    assert "max_length" in fields_of(fail_gen(gen_body(max_length=value)))


def test_bullet_points_and_draft_message_are_exclusive() -> None:
    err = fail_gen({"bullet_points": ["a"], "draft_message": "b"})
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert "draft_message" in fields_of(err)


def test_proofread_level_needs_draft_message() -> None:
    assert "proofread_level" in fields_of(fail_gen(gen_body(proofread_level="minimal")))


def test_draft_message_boundaries() -> None:
    validate_generation_request({"draft_message": "あ" * 5000}, CTX)
    assert "draft_message" in fields_of(fail_gen({"draft_message": "あ" * 5001}))
    assert "draft_message" in fields_of(fail_gen({"draft_message": ""}))


def test_bullet_points_boundaries_and_items() -> None:
    validate_generation_request(gen_body(bullet_points=["x"] * 20), CTX)
    assert "bullet_points" in fields_of(fail_gen(gen_body(bullet_points=["x"] * 21)))
    assert "bullet_points" in fields_of(fail_gen(gen_body(bullet_points=[])))
    fields = fields_of(fail_gen(gen_body(bullet_points=["ok", "", "  ", 1, "あ" * 201])))
    assert set(fields) == {
        "bullet_points[1]",
        "bullet_points[2]",
        "bullet_points[3]",
        "bullet_points[4]",
    }


def test_ids_have_length_limits() -> None:
    assert "event_id" in fields_of(fail_gen(gen_body(event_id="e" * 129)))
    assert "event_id" in fields_of(fail_gen(gen_body(event_id="")))
    assert "correlation_id" in fields_of(fail_gen(gen_body(correlation_id="c" * 129)))


def test_reference_messages_limits() -> None:
    validate_generation_request(gen_body(reference_messages=[{"body": "a"}] * 5), CTX)
    assert "reference_messages" in fields_of(
        fail_gen(gen_body(reference_messages=[{"body": "a"}] * 6))
    )
    fields = fields_of(
        fail_gen(
            gen_body(
                reference_messages=[
                    {"candidate_id": "c", "body": "b"},
                    {},
                    {"body": "あ" * 5001},
                ]
            )
        )
    )
    assert set(fields) == {
        "reference_messages[0]",
        "reference_messages[1]",
        "reference_messages[2].body",
    }


# ---- 廃止した項目と未知の項目 ----


@pytest.mark.parametrize(
    "name",
    [
        "event_info",
        "project_context",
        "fixed_hashtags",
        "allow_additional_hashtags",
        "reserved_length",
        "include_event_url",
        "content_instruction",
        "style_instruction",
        "schedule_tentative",
        "related_urls",
        "generation_mode",
        "message_type",
        "delivery_mode",
        "owner_id",
        "idempotency_key",
    ],
)
def test_retired_fields_are_rejected_with_the_field_name(name: str) -> None:
    err = fail_gen(gen_body(**{name: "x"}))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert err.http_status == 400
    assert list(fields_of(err)) == [name]
    assert "廃止" in fields_of(err)[name].reason


def test_unknown_fields_are_rejected() -> None:
    err = fail_gen(gen_body(whatever=1))
    assert fields_of(err)["whatever"].reason == "未知の項目です"


# ---- unsupported_value ----


def test_unsupported_platform_lists_platforms() -> None:
    err = fail_gen(gen_body(platform="tiktok"))
    item = fields_of(err)["platform"]
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert item.error_code is ErrorCode.UNSUPPORTED_VALUE
    assert item.supported_values == ("x", "instagram")


def test_unsupported_proofread_level_and_style_values() -> None:
    err = fail_gen({"draft_message": "x", "proofread_level": "extreme"})
    assert err.error.error_code is ErrorCode.UNSUPPORTED_VALUE
    err = fail_gen(gen_body(style_parameters={"tone": "angry", "output_language": "fr"}))
    assert set(fields_of(err)) == {"style_parameters.tone", "style_parameters.output_language"}
    err = fail_gen(gen_body(style_parameters={"hashtag_count": -1}))
    assert (
        fields_of(err)["style_parameters.hashtag_count"].error_code is ErrorCode.UNSUPPORTED_VALUE
    )


def test_mixed_codes_return_invalid_request_with_all_problems() -> None:
    err = fail_gen(gen_body(platform="tiktok", candidate_count=0, whatever=1))
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert set(fields_of(err)) == {"platform", "candidate_count", "whatever"}
    assert fields_of(err)["platform"].error_code is ErrorCode.UNSUPPORTED_VALUE


# ---- 再生成 ----


def test_regeneration_all_fields_are_optional() -> None:
    req = validate_regeneration_request({}, CTX)
    assert req.instruction is None and req.reference_messages is None
    assert req.candidate_count is None and req.candidate_id is None


def test_regeneration_fields_are_read() -> None:
    req = validate_regeneration_request(
        {
            "instruction": "もっと短く",
            "candidate_id": "c1",
            "style_preset_id": "formal",
            "style_parameters": {"tone": "formal"},
            "candidate_count": 2,
            "reference_messages": [],
            "correlation_id": "corr",
        },
        CTX,
    )
    assert req.instruction == "もっと短く" and req.candidate_id == "c1"
    assert req.style_preset_id == "formal" and req.style_overrides.tone == "formal"
    assert req.candidate_count == 2 and req.reference_messages == ()
    assert req.correlation_id == "corr"


def test_regeneration_instruction_boundaries() -> None:
    validate_regeneration_request({"instruction": "あ" * 2000}, CTX)
    assert "instruction" in fields_of(fail_regen({"instruction": "あ" * 2001}))
    assert "instruction" in fields_of(fail_regen({"instruction": ""}))


def test_regeneration_rejects_retired_and_unknown_fields_and_aggregates() -> None:
    err = fail_regen(
        {"additional_instruction": "x", "owner_id": "o", "candidate_count": 9, "zzz": 1}
    )
    assert err.error.error_code is ErrorCode.INVALID_REQUEST
    assert set(fields_of(err)) == {"additional_instruction", "owner_id", "candidate_count", "zzz"}
