"""SSM Parameter Store から Platform と Style_Preset を読む実装（要件 7.11、20.4、20.5）。

Lambda のウォームスタートに備え、読み込み結果を一定時間メモリに持つ。
期限が切れたら再取得するので、SSM の設定データを書き換えるだけでコードを変えずに
Platform や Style_Preset を足せる。
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from message_api.app.catalog import (
    CatalogConfigError,
    parse_platforms,
    parse_style_presets,
)
from message_api.domain.models import Platform, StylePreset

PLATFORMS_ENV = "PLATFORMS_PARAMETER_NAME"
STYLE_PRESETS_ENV = "STYLE_PRESETS_PARAMETER_NAME"

# キャッシュの既定の保持時間
DEFAULT_CACHE_TTL = timedelta(minutes=5)


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SsmCatalogSource:
    """SSM のパラメータを読む CatalogSource。"""

    def __init__(
        self,
        ssm_client: Any,
        *,
        platforms_parameter: str,
        style_presets_parameter: str,
        ttl: timedelta = DEFAULT_CACHE_TTL,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._ssm = ssm_client
        self._platforms_parameter = platforms_parameter
        self._style_presets_parameter = style_presets_parameter
        self._ttl = ttl
        self._clock = clock
        self._platforms: tuple[Platform, ...] | None = None
        self._platforms_loaded_at: datetime | None = None
        self._presets: tuple[StylePreset, ...] | None = None
        self._presets_loaded_at: datetime | None = None

    @classmethod
    def from_env(
        cls,
        ssm_client: Any,
        *,
        environ: dict[str, str] | None = None,
        ttl: timedelta = DEFAULT_CACHE_TTL,
        clock: Callable[[], datetime] = _utc_now,
    ) -> SsmCatalogSource:
        """環境変数からパラメータ名を読んで作る。未設定なら設定エラー。"""
        env = os.environ if environ is None else environ
        try:
            platforms_name = env[PLATFORMS_ENV]
            presets_name = env[STYLE_PRESETS_ENV]
        except KeyError as exc:
            raise CatalogConfigError(f"環境変数 {exc.args[0]} が設定されていません") from exc
        return cls(
            ssm_client,
            platforms_parameter=platforms_name,
            style_presets_parameter=presets_name,
            ttl=ttl,
            clock=clock,
        )

    def platforms(self) -> Sequence[Platform]:
        """Platform の一覧。キャッシュが有効ならそれを返し、期限切れなら再取得する。"""
        now = self._clock()
        if self._platforms is None or self._expired(self._platforms_loaded_at, now):
            self._platforms = parse_platforms(self._read_json(self._platforms_parameter))
            self._platforms_loaded_at = now
        return self._platforms

    def style_presets(self) -> Sequence[StylePreset]:
        """Style_Preset の一覧。キャッシュが有効ならそれを返し、期限切れなら再取得する。"""
        now = self._clock()
        if self._presets is None or self._expired(self._presets_loaded_at, now):
            self._presets = parse_style_presets(self._read_json(self._style_presets_parameter))
            self._presets_loaded_at = now
        return self._presets

    def _expired(self, loaded_at: datetime | None, now: datetime) -> bool:
        return loaded_at is None or now - loaded_at >= self._ttl

    def _read_json(self, name: str) -> Any:
        """パラメータの値を取得して JSON として読む。失敗は設定エラー。"""
        try:
            value = self._ssm.get_parameter(Name=name)["Parameter"]["Value"]
        except Exception as exc:
            raise CatalogConfigError(f"SSM パラメータ {name} を読めません") from exc
        try:
            return json.loads(value)
        except (TypeError, ValueError) as exc:
            raise CatalogConfigError(f"SSM パラメータ {name} の値が JSON ではありません") from exc
