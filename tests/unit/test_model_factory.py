"""生成モデルの切り替え（infra/model_factory.py）のテスト。"""

from __future__ import annotations

import pytest

from message_api.infra.bedrock_model import BedrockGenerationModel
from message_api.infra.mock_model import MockGenerationModel
from message_api.infra.model_factory import build_generation_model


def test_mock_mode_returns_mock_model() -> None:
    assert isinstance(build_generation_model({"MESSAGE_API_MODEL": "mock"}), MockGenerationModel)


def test_default_returns_bedrock_model_with_configured_id() -> None:
    model = build_generation_model({"MESSAGE_API_MODEL_ID": "example.model-v1"})
    assert isinstance(model, BedrockGenerationModel)
    assert model.model_id == "example.model-v1"


def test_missing_model_id_is_configuration_error() -> None:
    with pytest.raises(ValueError):
        build_generation_model({})
