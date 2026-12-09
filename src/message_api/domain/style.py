"""Style_Parameters の解決（要件 6.3〜6.5、6.10、7.13）。

優先順は「個別指定 ＞ Style_Preset ＞ 既定の Style_Preset」。
Platform のハッシュタグ数の上限を超える場合は上限に丸め、警告を 1 件返す。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

from message_api.domain.enums import WarningKind
from message_api.domain.models import StyleParameters, Warning

_STYLE_FIELDS: tuple[str, ...] = tuple(f.name for f in fields(StyleParameters))


@dataclass(frozen=True)
class ResolvedStyle:
    """解決後の Style_Parameters と、解決で生じた警告の一覧。"""

    parameters: StyleParameters
    warnings: tuple[Warning, ...] = ()


def resolve_style(
    preset: StyleParameters | None,
    overrides: Mapping[str, Any],
    default_preset: StyleParameters,
    platform_hashtag_limit: int | None = None,
) -> ResolvedStyle:
    """個別指定・Style_Preset・既定の優先順で Style_Parameters を解決する。

    各項目は、個別指定があればその値、なければ ``preset`` の値、
    ``preset`` が None（省略）なら ``default_preset`` の値とする（要件 6.3〜6.5）。
    結果は 6 項目すべてに値を持つ（要件 6.10）。
    ``platform_hashtag_limit`` が指定され、ハッシュタグ数がそれを超えるときは、
    上限の値に丸めて ``hashtag_count_capped`` の警告を 1 件返す（要件 7.13）。

    Args:
        preset: 指定された Style_Preset の値。省略時は None。
        overrides: 個別指定。キーは StyleParameters の項目名。値が None のキーは未指定として扱う。
        default_preset: 既定の Style_Preset の値。
        platform_hashtag_limit: Platform のハッシュタグ数の上限。None なら丸めない。

    Raises:
        ValueError: overrides に未知のキーがあるとき。
    """
    unknown = sorted(set(overrides) - set(_STYLE_FIELDS))
    if unknown:
        raise ValueError(f"未知の Style_Parameters の項目です: {', '.join(unknown)}")

    base = preset if preset is not None else default_preset
    values: dict[str, Any] = {name: getattr(base, name) for name in _STYLE_FIELDS}
    for name, value in overrides.items():
        if value is not None:
            values[name] = value
    resolved = StyleParameters(**values)

    warnings: tuple[Warning, ...] = ()
    if platform_hashtag_limit is not None and resolved.hashtag_count > platform_hashtag_limit:
        warnings = (
            Warning(
                kind=WarningKind.HASHTAG_COUNT_CAPPED,
                message="ハッシュタグの数が Platform の上限を超えたため、上限の値に丸めました",
                details={
                    "requested": resolved.hashtag_count,
                    "limit": platform_hashtag_limit,
                },
            ),
        )
        resolved = replace(resolved, hashtag_count=platform_hashtag_limit)
    return ResolvedStyle(parameters=resolved, warnings=warnings)
