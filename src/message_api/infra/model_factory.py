"""環境変数による生成モデルの切り替え（要件 24.4、26.5）。"""

from __future__ import annotations

from collections.abc import Mapping

from message_api.app.model_ports import GenerationModel
from message_api.infra.bedrock_model import BedrockGenerationModel
from message_api.infra.mock_model import MockGenerationModel

ENV_MODEL = "MESSAGE_API_MODEL"
ENV_MODEL_ID = "MESSAGE_API_MODEL_ID"
MODEL_MOCK = "mock"


def build_generation_model(env: Mapping[str, str]) -> GenerationModel:
    """``MESSAGE_API_MODEL=mock`` なら Mock_Model、そうでなければ Bedrock の実装を返す。

    Bedrock のモデル識別子は ``MESSAGE_API_MODEL_ID`` から読む。未設定なら ValueError。
    """
    if env.get(ENV_MODEL) == MODEL_MOCK:
        return MockGenerationModel()
    model_id = env.get(ENV_MODEL_ID)
    if not model_id:
        raise ValueError(f"{ENV_MODEL_ID} が設定されていません")
    return BedrockGenerationModel(model_id)
