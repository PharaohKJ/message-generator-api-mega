"""Platform と Style_Preset の一覧、設定データの読み込みの単体テスト。"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.app.catalog import (
    CatalogConfigError,
    build_validation_context,
    get_default_style_preset,
    get_style_preset,
    list_platforms,
    list_style_presets,
    parse_platforms,
    parse_style_presets,
)
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError
from message_api.domain.models import Platform, StylePreset
from message_api.infra.ssm_catalog import SsmCatalogSource

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cdk"))
import settings_data  # noqa: E402

PLATFORMS_JSON = settings_data.platforms_json()
PRESETS_JSON = settings_data.style_presets_json()


class FakeSource:
    def __init__(self) -> None:
        self._platforms = parse_platforms(json.loads(PLATFORMS_JSON))
        self._presets = parse_style_presets(json.loads(PRESETS_JSON))

    def platforms(self) -> Sequence[Platform]:
        return self._platforms

    def style_presets(self) -> Sequence[StylePreset]:
        return self._presets


def test_list_platforms_shape() -> None:
    response = list_platforms(FakeSource())
    assert response.status == 200
    items = response.body["items"]
    assert [i["id"] for i in items] == ["x", "instagram", "facebook"]
    assert items[0] == {
        "id": "x",
        "display_name": "X",
        "max_length": 280,
        "length_counting": "weighted",
        "max_hashtags": 5,
        "url_length_counting": "fixed_23",
    }


def test_list_style_presets_has_one_default_in_japanese() -> None:
    response = list_style_presets(FakeSource())
    items = response.body["items"]
    assert [i["id"] for i in items] == ["standard", "polite", "casual"]
    defaults = [i for i in items if i["is_default"]]
    assert len(defaults) == 1
    assert defaults[0]["style_parameters"]["output_language"] == "ja"
    assert set(defaults[0]["style_parameters"]) == {
        "tone",
        "writing_style",
        "length",
        "emoji_amount",
        "hashtag_count",
        "output_language",
    }


def _presets_with(mutate: Any) -> dict[str, Any]:
    data = json.loads(PRESETS_JSON)
    mutate(data["style_presets"])
    return data


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p[0].update(default=False),  # 既定がない
        lambda p: p[1].update(default=True),  # 既定が 2 つ
        lambda p: p[0]["style_parameters"].update(output_language="en"),  # 既定が日本語でない
        lambda p: p[1].update(id="standard"),  # ID の重複
        lambda p: p[0]["style_parameters"].pop("tone"),  # 項目の欠落
        lambda p: p[0]["style_parameters"].update(hashtag_count="3"),  # 型の不正
        lambda p: p.clear(),
    ],
)
def test_invalid_style_presets_raise_config_error(mutate: Any) -> None:
    with pytest.raises(CatalogConfigError):
        parse_style_presets(_presets_with(mutate))


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"platforms": []},
        {"platforms": [{"id": "x", "display_name": "X"}]},
        {"platforms": [{"id": "x", "display_name": "X", "profile": {"max_length": 0}}]},
    ],
)
def test_invalid_platforms_raise_config_error(raw: Any) -> None:
    with pytest.raises(CatalogConfigError):
        parse_platforms(raw)


def test_get_style_preset_found_and_default() -> None:
    source = FakeSource()
    assert get_style_preset(source, "casual").display_name == "カジュアル"
    assert get_default_style_preset(source).preset_id == "standard"


def test_get_style_preset_unknown_raises_unknown_style_preset() -> None:
    with pytest.raises(ApiError) as info:
        get_style_preset(FakeSource(), "nope")
    assert info.value.error.error_code == ErrorCode.UNKNOWN_STYLE_PRESET
    assert info.value.http_status == 400


def test_build_validation_context() -> None:
    context = build_validation_context(FakeSource())
    assert list(context.platform_ids) == ["x", "instagram", "facebook"]
    for key, values in settings_data.STYLE_CHOICES.items():
        assert set(context.style_options[key]) >= set(values)


# ---- SSM からの読み込み ----


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2025, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


NAMES = ("/message-api/test/platforms", "/message-api/test/style-presets")


def _put(ssm: Any, name: str, value: str) -> None:
    ssm.put_parameter(Name=name, Value=value, Type="String", Overwrite=True)


@pytest.fixture
def ssm() -> Any:
    with mock_aws():
        client = boto3.client("ssm", region_name="ap-northeast-1")
        _put(client, NAMES[0], PLATFORMS_JSON)
        _put(client, NAMES[1], PRESETS_JSON)
        yield client


def test_loads_from_ssm(ssm: Any) -> None:
    source = SsmCatalogSource.from_env(
        ssm,
        environ={
            "PLATFORMS_PARAMETER_NAME": NAMES[0],
            "STYLE_PRESETS_PARAMETER_NAME": NAMES[1],
        },
    )
    assert [p.platform_id for p in source.platforms()] == ["x", "instagram", "facebook"]
    assert get_default_style_preset(source).preset_id == "standard"


def test_missing_env_raises_config_error(ssm: Any) -> None:
    with pytest.raises(CatalogConfigError):
        SsmCatalogSource.from_env(ssm, environ={})


def test_cache_and_refresh_after_expiry(ssm: Any) -> None:
    clock = Clock()
    source = SsmCatalogSource(
        ssm, platforms_parameter=NAMES[0], style_presets_parameter=NAMES[1], clock=clock
    )
    assert len(source.platforms()) == 3

    # 設定データに Platform を足す（コードは変えない、要件 7.11）
    data = json.loads(PLATFORMS_JSON)
    data["platforms"].append(
        {
            "id": "threads",
            "display_name": "Threads",
            "profile": {
                "max_length": 500,
                "counting_method": "code_points",
                "max_hashtags": 1,
                "url_counting": "actual",
            },
        }
    )
    _put(ssm, NAMES[0], json.dumps(data))

    clock.now += timedelta(minutes=4)
    assert len(source.platforms()) == 3  # 期限内はキャッシュを返す
    clock.now += timedelta(minutes=1)
    assert [p.platform_id for p in source.platforms()][-1] == "threads"  # 期限後に反映


def test_invalid_ssm_value_raises_config_error(ssm: Any) -> None:
    _put(ssm, NAMES[1], "not json")
    source = SsmCatalogSource(ssm, platforms_parameter=NAMES[0], style_presets_parameter=NAMES[1])
    with pytest.raises(CatalogConfigError):
        source.style_presets()


def test_missing_parameter_raises_config_error(ssm: Any) -> None:
    source = SsmCatalogSource(ssm, platforms_parameter="/none", style_presets_parameter=NAMES[1])
    with pytest.raises(CatalogConfigError):
        source.platforms()
