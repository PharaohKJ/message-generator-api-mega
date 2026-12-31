"""proofread_message を MockGenerationModel と組み合わせて確かめる単体テスト。"""

from __future__ import annotations

import pytest

from message_api.app.model_ports import Prompt
from message_api.app.proofreading import proofread_message
from message_api.domain.enums import ChangeKind, ErrorCode, GenerationMode, ProofreadLevel
from message_api.domain.errors import ApiError
from message_api.domain.models import PlatformProfile, StyleParameters
from message_api.infra.mock_model import MARK_TOO_LONG, MockGenerationModel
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


def prompt(draft: str, level: ProofreadLevel | None = None) -> Prompt:
    return Prompt(
        generation_mode=GenerationMode.PROOFREAD,
        platform_id="x",
        platform_profile=PROFILE,
        style_parameters=STYLE,
        template_version="v1",
        context=make_context(),
        draft_message=draft,
        proofread_level=level,
    )


def test_通常の校正は変更つきの1件を返す() -> None:
    result = proofread_message(MockGenerationModel(), prompt("お知らせ\u3000\u3000です"))
    assert result.candidate.body == "お知らせ\u3000です"
    assert result.candidate.changes is not None and len(result.candidate.changes) == 1
    assert result.proofread_level is ProofreadLevel.STANDARD
    assert result.model_id == "mock-model"


def test_直す箇所なしは同一本文と変更0件() -> None:
    result = proofread_message(MockGenerationModel(), prompt("そのままの文です"))
    assert result.candidate.body == "そのままの文です"
    assert result.candidate.changes == ()


def test_too_long_は_standard_で_length_limit_unmet() -> None:
    with pytest.raises(ApiError) as exc:
        proofread_message(MockGenerationModel(), prompt(f"本文 {MARK_TOO_LONG}"))
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET


def test_too_long_は_minimal_で範囲外の変更が戻り成功する() -> None:
    result = proofread_message(
        MockGenerationModel(), prompt(f"本文 {MARK_TOO_LONG}", ProofreadLevel.MINIMAL)
    )
    # 文字数調整は minimal の範囲外なので戻され、本文は上限内のまま
    assert result.candidate.body == f"本文 {MARK_TOO_LONG}"
    assert result.candidate.changes == ()


def test_minimal_の変更は許された種別だけ() -> None:
    result = proofread_message(
        MockGenerationModel(), prompt("お知らせ\u3000\u3000です", ProofreadLevel.MINIMAL)
    )
    assert result.candidate.changes is not None
    assert {c.kind for c in result.candidate.changes} <= {
        ChangeKind.TYPO,
        ChangeKind.GRAMMAR,
        ChangeKind.NOTATION,
    }
    assert result.candidate.body == "お知らせ\u3000です"
