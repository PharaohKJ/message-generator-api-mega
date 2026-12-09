"""resolve_style の単体テスト（要件 6.3〜6.5、6.10、7.13）。"""

from __future__ import annotations

import pytest

from message_api.domain.enums import WarningKind
from message_api.domain.models import StyleParameters
from message_api.domain.style import resolve_style

DEFAULT = StyleParameters("standard", "desu_masu", "medium", "few", 2, "ja")
PRESET = StyleParameters("casual", "plain", "short", "many", 4, "en")


def test_個別指定がPresetと既定より優先される() -> None:
    result = resolve_style(PRESET, {"tone": "formal", "hashtag_count": 1}, DEFAULT)
    assert result.parameters.tone == "formal"
    assert result.parameters.hashtag_count == 1
    assert result.parameters.length == "short"


def test_Preset省略で既定を使う() -> None:
    result = resolve_style(None, {}, DEFAULT)
    assert result.parameters == DEFAULT
    assert result.warnings == ()


def test_Preset省略でも個別指定は既定より優先される() -> None:
    result = resolve_style(None, {"output_language": "en"}, DEFAULT)
    assert result.parameters.output_language == "en"
    assert result.parameters.tone == DEFAULT.tone


def test_Preset指定時は個別のない項目がPresetの値になる() -> None:
    result = resolve_style(PRESET, {"emoji_amount": "none"}, DEFAULT)
    assert result.parameters == StyleParameters("casual", "plain", "short", "none", 4, "en")


def test_値がNoneの個別指定は未指定として扱う() -> None:
    result = resolve_style(PRESET, {"tone": None, "hashtag_count": None}, DEFAULT)
    assert result.parameters == PRESET


def test_6項目が必ず埋まる() -> None:
    result = resolve_style(None, {}, DEFAULT)
    assert len(result.parameters.to_dict()) == 6
    assert all(v is not None for v in result.parameters.to_dict().values())


def test_ハッシュタグ数が上限を超えると上限に丸めて警告する() -> None:
    result = resolve_style(PRESET, {"hashtag_count": 10}, DEFAULT, platform_hashtag_limit=3)
    assert result.parameters.hashtag_count == 3
    assert len(result.warnings) == 1
    warning = result.warnings[0]
    assert warning.kind is WarningKind.HASHTAG_COUNT_CAPPED
    assert warning.details == {"requested": 10, "limit": 3}


@pytest.mark.parametrize("limit", [4, 5, None])
def test_上限以下または上限なしなら丸めない(limit: int | None) -> None:
    result = resolve_style(PRESET, {}, DEFAULT, platform_hashtag_limit=limit)
    assert result.parameters.hashtag_count == 4
    assert result.warnings == ()


def test_未知のキーはValueError() -> None:
    with pytest.raises(ValueError, match="unknown_key"):
        resolve_style(None, {"unknown_key": "x"}, DEFAULT)
