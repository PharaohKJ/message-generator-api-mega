"""Amazon Bedrock を使う生成モデル（本番用）。"""

from __future__ import annotations

from message_api.app.model_ports import ModelOutput, Prompt


class BedrockGenerationModel:
    """Bedrock の Converse API を呼ぶ実装の入れ物。

    モデル識別子は設定から受け取る（要件 24.4）。呼び出しの実装は後続のタスクで加える。
    実装時は ThrottlingException を ModelUnavailableError に写す（要件 14.5）。
    """

    def __init__(self, model_id: str) -> None:
        self.model_id = model_id

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        raise NotImplementedError("BedrockGenerationModel は未実装です")
