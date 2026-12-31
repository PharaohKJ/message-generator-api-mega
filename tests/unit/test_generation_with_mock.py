"""generate_candidates を MockGenerationModel と組み合わせて確かめる単体テスト。"""

from __future__ import annotations

import pytest

from message_api.app.generation import generate_candidates
from message_api.app.model_ports import ModelUnavailableError, Prompt
from message_api.domain.enums import ErrorCode, GenerationMode
from message_api.domain.errors import ApiError
from message_api.domain.models import PlatformProfile, StyleParameters
from message_api.infra.mock_model import (
    MARK_DUPLICATE,
    MARK_TOO_LONG,
    MARK_UNAVAILABLE,
    MockGenerationModel,
)
from tests.unit.prompt_support import make_context

PROFILE = PlatformProfile(
    max_length=60, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters(
    tone="friendly",
    writing_style="polite",
    length="short",
    emoji_amount="none",
    hashtag_count=2,
    output_language="ja",
)


def prompt(*bullets: str) -> Prompt:
    return Prompt(
        generation_mode=GenerationMode.FROM_BULLETS,
        platform_id="x",
        platform_profile=PROFILE,
        style_parameters=STYLE,
        template_version="v1",
        context=make_context(),
        bullet_points=bullets,
    )


def test_plain_generation_returns_n_candidates() -> None:
    result = generate_candidates(MockGenerationModel(), prompt("開催"), 3)
    assert len(result.candidates) == 3
    assert len({c.body for c in result.candidates}) == 3
    assert result.warnings == ()
    assert all(len(c.bullet_reflections or ()) == 1 for c in result.candidates)
    assert all(len(c.hashtags) <= 2 for c in result.candidates)


def test_too_long_marker_fails_with_length_limit_unmet() -> None:
    with pytest.raises(ApiError) as exc:
        generate_candidates(MockGenerationModel(), prompt(MARK_TOO_LONG), 2)
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET


def test_duplicate_marker_fails_with_no_new_candidate() -> None:
    with pytest.raises(ApiError) as exc:
        generate_candidates(
            MockGenerationModel(), prompt(MARK_DUPLICATE), 2, previous_bodies=["既出の案"]
        )
    assert exc.value.error.error_code is ErrorCode.NO_NEW_CANDIDATE
    assert exc.value.error.retryable is False


def test_duplicate_marker_all_rounds_duplicate_even_with_many_previous() -> None:
    """既出が複数でも、重複のしるしでは全ラウンドで新規が出ず no_new_candidate になる。"""
    with pytest.raises(ApiError) as exc:
        generate_candidates(
            MockGenerationModel(), prompt(MARK_DUPLICATE), 3, previous_bodies=["a", "b"]
        )
    assert exc.value.error.error_code is ErrorCode.NO_NEW_CANDIDATE


def test_unavailable_marker_propagates() -> None:
    with pytest.raises(ModelUnavailableError):
        generate_candidates(MockGenerationModel(), prompt(MARK_UNAVAILABLE), 1)
