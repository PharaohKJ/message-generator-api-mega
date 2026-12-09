"""Platform と Style_Preset の一覧、および設定データの検証（要件 6.1、6.6、6.9、7.1、7.3、20.4）。

AWS に依存しない。設定データの取得元は ``CatalogSource`` として注入する。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from message_api.api.dispatcher import ApiResponse
from message_api.api.validation import ValidationContext
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import (
    ErrorItem,
    Platform,
    PlatformProfile,
    StyleParameters,
    StylePreset,
)

# 既定の出力言語（要件 6.6）
DEFAULT_OUTPUT_LANGUAGE = "ja"

# Style_Parameters の選択肢の既定値（要件 6.2）。Style_Preset が使う値は、読み込み時にここへ加える。
DEFAULT_STYLE_OPTIONS: Mapping[str, tuple[str, ...]] = {
    "tone": ("friendly", "formal", "casual", "enthusiastic"),
    "writing_style": ("polite", "plain", "conversational"),
    "length": ("short", "medium", "long"),
    "emoji_amount": ("none", "few", "many"),
    "output_language": ("ja", "en"),
}


class CatalogConfigError(Exception):
    """設定データ（Platform や Style_Preset の JSON）が不正であることを示す。"""


class CatalogSource(Protocol):
    """Platform と Style_Preset の取得元。"""

    def platforms(self) -> Sequence[Platform]:
        """提供しているすべての Platform を返す。"""
        ...

    def style_presets(self) -> Sequence[StylePreset]:
        """提供しているすべての Style_Preset を返す。"""
        ...


# ---- 設定データの変換と検査 ----


def _require(data: Any, key: str, kind: type | tuple[type, ...], where: str) -> Any:
    """辞書から型つきで値を取り出す。不正なら設定エラー。bool は int として扱わない。"""
    if not isinstance(data, Mapping) or key not in data:
        raise CatalogConfigError(f"{where} に {key} がありません")
    value = data[key]
    if not isinstance(value, kind) or (isinstance(value, bool) and kind is int):
        raise CatalogConfigError(f"{where} の {key} の型が不正です")
    return value


def parse_platforms(raw: Any) -> tuple[Platform, ...]:
    """SSM の Platform の JSON（``{"platforms": [...]}``）を Platform の並びに変換する。"""
    items = _require(raw, "platforms", list, "Platform の設定")
    result: list[Platform] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        where = f"platforms[{index}]"
        platform_id = _require(item, "id", str, where)
        if not platform_id or platform_id in seen:
            raise CatalogConfigError(f"{where} の id が空か重複しています")
        seen.add(platform_id)
        profile = _require(item, "profile", dict, where)
        max_length = _require(profile, "max_length", int, f"{where}.profile")
        max_hashtags = _require(profile, "max_hashtags", int, f"{where}.profile")
        if max_length < 1 or max_hashtags < 0:
            raise CatalogConfigError(f"{where}.profile の上限値が範囲外です")
        result.append(
            Platform(
                platform_id=platform_id,
                display_name=_require(item, "display_name", str, where),
                profile=PlatformProfile(
                    max_length=max_length,
                    count_method=_require(profile, "counting_method", str, f"{where}.profile"),
                    max_hashtags=max_hashtags,
                    url_count_method=_require(profile, "url_counting", str, f"{where}.profile"),
                ),
            )
        )
    if not result:
        raise CatalogConfigError("Platform が 1 件もありません")
    return tuple(result)


def validate_style_presets(presets: Sequence[StylePreset]) -> None:
    """Style_Preset の一覧を検査する。違反は設定エラー。

    ID が重複しないこと、既定が 1 つだけであること、既定の出力言語が日本語であること（要件 6.6）。
    """
    if not presets:
        raise CatalogConfigError("Style_Preset が 1 件もありません")
    ids = [p.preset_id for p in presets]
    if len(set(ids)) != len(ids):
        raise CatalogConfigError("Style_Preset の id が重複しています")
    defaults = [p for p in presets if p.is_default]
    if len(defaults) != 1:
        raise CatalogConfigError("既定の Style_Preset は 1 つだけにしてください")
    if defaults[0].parameters.output_language != DEFAULT_OUTPUT_LANGUAGE:
        raise CatalogConfigError("既定の Style_Preset の出力言語は日本語（ja）にしてください")


def parse_style_presets(raw: Any) -> tuple[StylePreset, ...]:
    """SSM の Style_Preset の JSON（``{"style_presets": [...]}``）を変換し、検査する。"""
    items = _require(raw, "style_presets", list, "Style_Preset の設定")
    result: list[StylePreset] = []
    for index, item in enumerate(items):
        where = f"style_presets[{index}]"
        params = _require(item, "style_parameters", dict, where)
        pw = f"{where}.style_parameters"
        hashtag_count = _require(params, "hashtag_count", int, pw)
        if hashtag_count < 0:
            raise CatalogConfigError(f"{pw} の hashtag_count が範囲外です")
        result.append(
            StylePreset(
                preset_id=_require(item, "id", str, where),
                display_name=_require(item, "display_name", str, where),
                description=_require(item, "description", str, where),
                parameters=StyleParameters(
                    tone=_require(params, "tone", str, pw),
                    writing_style=_require(params, "writing_style", str, pw),
                    length=_require(params, "length", str, pw),
                    emoji_amount=_require(params, "emoji_amount", str, pw),
                    hashtag_count=hashtag_count,
                    output_language=_require(params, "output_language", str, pw),
                ),
                is_default=_require(item, "default", bool, where),
            )
        )
    validate_style_presets(result)
    return tuple(result)


# ---- ユースケース ----


def list_platforms(source: CatalogSource) -> ApiResponse:
    """GET /v1/platforms。提供しているすべての Platform と Platform_Profile を返す（要件 7.1）。"""
    items = [
        {
            "id": p.platform_id,
            "display_name": p.display_name,
            "max_length": p.profile.max_length,
            "length_counting": p.profile.count_method,
            "max_hashtags": p.profile.max_hashtags,
            "url_length_counting": p.profile.url_count_method,
        }
        for p in source.platforms()
    ]
    return ApiResponse(status=200, body={"items": items})


def list_style_presets(source: CatalogSource) -> ApiResponse:
    """GET /v1/style-presets。提供しているすべての Style_Preset を返す（要件 6.1）。"""
    items = [
        {
            "id": p.preset_id,
            "display_name": p.display_name,
            "description": p.description,
            "style_parameters": p.parameters.to_dict(),
            "is_default": p.is_default,
        }
        for p in source.style_presets()
    ]
    return ApiResponse(status=200, body={"items": items})


def build_validation_context(source: CatalogSource) -> ValidationContext:
    """入力の検証に渡す Platform の ID の一覧と Style_Parameters の選択肢を作る。

    選択肢は既定の選択肢に、Style_Preset が使う値を加えたもの。
    拡張点: Message_Type ごとに使える Platform を絞る場合（要件 20.7）は、ここで
    Message_Type を受け取って platform_ids を絞る。現状は sns_post がすべての Platform を使える。
    """
    options: dict[str, list[str]] = {k: list(v) for k, v in DEFAULT_STYLE_OPTIONS.items()}
    for preset in source.style_presets():
        for key, value in preset.parameters.to_dict().items():
            if key in options and value not in options[key]:
                options[key].append(value)
    return ValidationContext.of([p.platform_id for p in source.platforms()], options)


def get_style_preset(source: CatalogSource, preset_id: str) -> StylePreset:
    """ID で Style_Preset を探す。存在しなければ 400 の unknown_style_preset（要件 6.9）。"""
    presets = source.style_presets()
    for preset in presets:
        if preset.preset_id == preset_id:
            return preset
    raise ApiError(
        build_error(
            ErrorCode.UNKNOWN_STYLE_PRESET,
            f"Style_Preset {preset_id} は存在しません",
            errors=[
                ErrorItem(
                    field="style_preset_id",
                    reason="存在しない Style_Preset の ID です",
                    error_code=ErrorCode.UNKNOWN_STYLE_PRESET,
                    supported_values=tuple(p.preset_id for p in presets),
                )
            ],
        )
    )


def get_default_style_preset(source: CatalogSource) -> StylePreset:
    """既定の Style_Preset を返す。なければ設定エラー。"""
    for preset in source.style_presets():
        if preset.is_default:
            return preset
    raise CatalogConfigError("既定の Style_Preset がありません")
