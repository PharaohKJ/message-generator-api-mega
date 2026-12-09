"""Property 3: Style_Parameters の解決は優先順と全項目性を満たす

**Validates: Requirements 6.3, 6.4, 6.5, 6.10, 7.13**
"""

from __future__ import annotations

import copy
from dataclasses import fields
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from message_api.domain.enums import WarningKind
from message_api.domain.models import StyleParameters
from message_api.domain.style import resolve_style

_FIELD_NAMES = tuple(f.name for f in fields(StyleParameters))

_text = st.sampled_from(["a", "b", "c", "d", "e"])
_count = st.integers(min_value=0, max_value=20)

_VALUE_STRATEGIES: dict[str, st.SearchStrategy[Any]] = {
    "tone": _text,
    "writing_style": _text,
    "length": _text,
    "emoji_amount": _text,
    "hashtag_count": _count,
    "output_language": _text,
}


def style_parameters() -> st.SearchStrategy[StyleParameters]:
    """StyleParameters を作る戦略。"""
    return st.builds(StyleParameters, **_VALUE_STRATEGIES)


@st.composite
def overrides_dicts(draw: st.DrawFn) -> dict[str, Any]:
    """各キーを任意に省略または None にした個別指定の dict。"""
    result: dict[str, Any] = {}
    for name in _FIELD_NAMES:
        kind = draw(st.sampled_from(["omit", "none", "value"]))
        if kind == "none":
            result[name] = None
        elif kind == "value":
            result[name] = draw(_VALUE_STRATEGIES[name])
    return result


_presets = st.one_of(st.none(), style_parameters())
_limits = st.one_of(st.none(), _count)


def _expected(
    preset: StyleParameters | None,
    overrides: dict[str, Any],
    default: StyleParameters,
) -> dict[str, Any]:
    base = preset if preset is not None else default
    return {
        name: overrides[name] if overrides.get(name) is not None else getattr(base, name)
        for name in _FIELD_NAMES
    }


@given(preset=_presets, overrides=overrides_dicts(), default=style_parameters())
def test_priority_and_completeness(
    preset: StyleParameters | None,
    overrides: dict[str, Any],
    default: StyleParameters,
) -> None:
    """Property 3: 個別指定 ＞ Preset ＞ 既定の優先順で、全 6 項目に値を持つ。

    Validates: Requirements 6.3, 6.4, 6.5, 6.10
    """
    result = resolve_style(preset, overrides, default)
    actual = result.parameters.to_dict()
    assert all(v is not None for v in actual.values())
    assert set(actual) == set(_FIELD_NAMES)
    assert actual == _expected(preset, overrides, default)
    assert result.warnings == ()


@given(
    preset=_presets,
    overrides=overrides_dicts(),
    default=style_parameters(),
    limit=_limits,
)
def test_hashtag_count_is_capped_with_one_warning(
    preset: StyleParameters | None,
    overrides: dict[str, Any],
    default: StyleParameters,
    limit: int | None,
) -> None:
    """Property 3: 上限超過時のみ上限に丸め警告 1 件、他の項目は変わらない。

    Validates: Requirements 7.13
    """
    expected = _expected(preset, overrides, default)
    result = resolve_style(preset, overrides, default, limit)
    actual = result.parameters.to_dict()

    if limit is not None and expected["hashtag_count"] > limit:
        assert actual["hashtag_count"] == limit
        assert len(result.warnings) == 1
        assert result.warnings[0].kind == WarningKind.HASHTAG_COUNT_CAPPED
    else:
        assert actual["hashtag_count"] == expected["hashtag_count"]
        assert result.warnings == ()

    for name in _FIELD_NAMES:
        if name != "hashtag_count":
            assert actual[name] == expected[name]


@given(
    preset=_presets,
    overrides=overrides_dicts(),
    default=style_parameters(),
    limit=_limits,
)
def test_resolution_is_idempotent_and_does_not_mutate_inputs(
    preset: StyleParameters | None,
    overrides: dict[str, Any],
    default: StyleParameters,
    limit: int | None,
) -> None:
    """Property 3: 同じ入力なら結果が等しく、入力を破壊しない。

    Validates: Requirements 6.3, 6.4, 6.5, 6.10, 7.13
    """
    overrides_before = copy.deepcopy(overrides)
    preset_before = copy.deepcopy(preset)
    default_before = copy.deepcopy(default)

    first = resolve_style(preset, overrides, default, limit)
    second = resolve_style(preset, overrides, default, limit)

    assert first == second
    assert overrides == overrides_before
    assert preset == preset_before
    assert default == default_before


@given(
    preset=_presets,
    overrides=overrides_dicts(),
    default=style_parameters(),
    unknown=st.text(min_size=1, max_size=8),
)
def test_unknown_override_key_raises_value_error(
    preset: StyleParameters | None,
    overrides: dict[str, Any],
    default: StyleParameters,
    unknown: str,
) -> None:
    """Property 3: 未知のキーを含む個別指定は ValueError になる。

    Validates: Requirements 6.3, 6.10
    """
    assume(unknown not in _FIELD_NAMES)
    with pytest.raises(ValueError):
        resolve_style(preset, {**overrides, unknown: "x"}, default)
