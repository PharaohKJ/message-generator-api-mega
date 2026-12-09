"""Mock_Model と build_generation_model の単体テスト（要件 26.5、26.6）。"""

from __future__ import annotations

import pytest

from message_api.app.model_ports import ModelUnavailableError, Prompt
from message_api.domain.counting import count_text_length
from message_api.domain.enums import ErrorCode, GenerationMode, ProofreadLevel
from message_api.domain.models import EventInfo, PlatformProfile, StyleParameters
from message_api.domain.proofread import apply_changes, validate_changes
from message_api.infra.bedrock_model import BedrockGenerationModel
from message_api.infra.mock_model import MockGenerationModel
from message_api.infra.model_factory import build_generation_model

PROFILE = PlatformProfile(
    max_length=140, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters("friendly", "polite", "short", "few", 2, "ja")


def make_prompt(**kwargs) -> Prompt:
    base = {
        "generation_mode": GenerationMode.GENERATE,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": STYLE,
        "template_version": "v1",
        "event_info": EventInfo(event_name="春の祭り"),
    }
    base.update(kwargs)
    return Prompt(**base)


def test_default_output_is_deterministic_distinct_and_within_limit() -> None:
    model = MockGenerationModel()
    first = model.generate(make_prompt(), 3)
    second = model.generate(make_prompt(), 3)
    assert first == second
    assert len(first.candidates) == 3
    assert len(set(first.candidates)) == 3
    for body in first.candidates:
        assert "春の祭り" in body
        assert count_text_length(body, PROFILE) <= PROFILE.max_length
        assert body.count("#") <= PROFILE.max_hashtags
    assert first.model_id == "mock-model"
    assert first.input_tokens > 0 and first.output_tokens > 0


def test_regeneration_avoids_previous_bodies() -> None:
    model = MockGenerationModel()
    first = model.generate(make_prompt(), 2).candidates
    again = model.generate(make_prompt(previous_bodies=first), 2).candidates
    assert not set(first) & set(again)


def test_too_long_exceeds_limit() -> None:
    out = MockGenerationModel().generate(make_prompt(additional_instruction="[mock:too_long]"), 2)
    assert all(count_text_length(b, PROFILE) > PROFILE.max_length for b in out.candidates)


def test_duplicate_returns_previous_bodies() -> None:
    prompt = make_prompt(bullet_points=("[mock:duplicate]",), previous_bodies=("既出A", "既出B"))
    out = MockGenerationModel().generate(prompt, 3)
    assert out.candidates == ("既出A", "既出B", "既出A")


def test_unavailable_raises_model_unavailable() -> None:
    prompt = make_prompt(event_info=EventInfo(event_name="[mock:unavailable]"))
    with pytest.raises(ModelUnavailableError) as info:
        MockGenerationModel().generate(prompt, 1)
    assert info.value.error.error_code is ErrorCode.MODEL_UNAVAILABLE
    assert info.value.error.retryable is True


def test_timeout_sleeps_without_real_time() -> None:
    waited: list[float] = []
    model = MockGenerationModel(sleep=waited.append)
    model.generate(make_prompt(style_instruction="[mock:timeout:7]"), 1)
    model.generate(make_prompt(style_instruction="[mock:timeout]"), 1)
    assert waited == [7, 30]


def test_policy_violation_mark_is_in_body() -> None:
    out = MockGenerationModel().generate(
        make_prompt(additional_instruction="[mock:policy_violation]"), 2
    )
    assert all("[mock:policy_violation]" in b for b in out.candidates)


def proofread_prompt(draft: str, **kwargs) -> Prompt:
    return make_prompt(
        generation_mode=GenerationMode.PROOFREAD,
        draft_message=draft,
        proofread_level=ProofreadLevel.MINIMAL,
        **kwargs,
    )


def test_proofread_changes_match_proofread_body() -> None:
    draft = "こんにちは　　　世界　　です　"
    out = MockGenerationModel().generate(proofread_prompt(draft), 1)
    assert out.proofread_body == "こんにちは　世界　です　"
    assert len(out.changes) == 2
    validate_changes(draft, out.changes, out.proofread_body)
    assert apply_changes(draft, out.changes) == out.proofread_body


def test_proofread_without_issue_returns_same_body() -> None:
    out = MockGenerationModel().generate(proofread_prompt("問題なし"), 1)
    assert out.proofread_body == "問題なし"
    assert out.changes == ()


def test_proofread_too_long_is_consistent_and_exceeds_limit() -> None:
    draft = "短い本文[mock:too_long]"
    out = MockGenerationModel().generate(proofread_prompt(draft), 1)
    assert out.proofread_body is not None
    assert apply_changes(draft, out.changes) == out.proofread_body
    assert count_text_length(out.proofread_body, PROFILE) > PROFILE.max_length


def test_build_generation_model_switches_by_env() -> None:
    assert isinstance(build_generation_model({"MESSAGE_API_MODEL": "mock"}), MockGenerationModel)
    model = build_generation_model({"MESSAGE_API_MODEL_ID": "anthropic.test"})
    assert isinstance(model, BedrockGenerationModel)
    assert model.model_id == "anthropic.test"
    with pytest.raises(ValueError):
        build_generation_model({})
