"""Amazon Bedrock を使う生成モデル（本番用）。

Bedrock Runtime の Converse API を東京リージョンのオンデマンドで呼ぶ（要件 3.1、24.4）。
モデルの出力は JSON で受け取り、解析できなければ 1 回だけやり直す。
利用者の入力と生成した文章は、ログに出さない（P15）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, ConnectionError, ReadTimeoutError

from message_api.app.model_ports import ModelOutput, ModelUnavailableError, Prompt
from message_api.domain.enums import (
    ChangeKind,
    ErrorCode,
    GenerationMode,
    ProofreadLevel,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import Change
from message_api.infra.prompt_builder import build_system_prompt, build_user_message

logger = logging.getLogger(__name__)

# 東京リージョン。初版はこのリージョンのオンデマンドだけを使う。
BEDROCK_REGION = "ap-northeast-1"

# Sync_Timeout（既定 25 秒、要件 16.4）より短くする。SDK の再試行はしない
# （再試行は retryable な 503 を受けた Rails_Job が行う）。
CONNECT_TIMEOUT_SECONDS = 3
READ_TIMEOUT_SECONDS = 20

# 出力が JSON として不正だったときのやり直しの回数
MAX_PARSE_RETRIES = 1

MAX_OUTPUT_TOKENS = 2048
GENERATE_TEMPERATURE = 0.8
PROOFREAD_TEMPERATURE = 0.2

# 一時的な障害として扱う Bedrock のエラーコード（retryable、503 model_unavailable）
_TRANSIENT_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "ServiceQuotaExceededException",
        "ModelTimeoutException",
        "ModelNotReadyException",
        "ModelErrorException",
        "ServiceUnavailableException",
        "InternalServerException",
        "RequestTimeout",
        "RequestTimeoutException",
    }
)

_JSON_ONLY = "出力は JSON オブジェクト 1 つだけにし、前後に説明やコードブロックを付けない。形式:"

_LEVEL_GUIDE = {
    ProofreadLevel.MINIMAL: "誤字脱字・文法・表記ゆれだけを直す。文体や構成は変えない。",
    ProofreadLevel.STANDARD: "誤字脱字・文法・表記ゆれに加え、読みにくい表現を最小限で整える。",
    ProofreadLevel.REWRITE: "意味を保ったまま、指定のスタイルに合わせて自由に書き直してよい。",
}


class InvalidModelOutputError(ApiError):
    """モデルの出力を解析できないときの例外。retryable ではない内部エラー（500）。"""

    def __init__(self) -> None:
        super().__init__(build_error(ErrorCode.INTERNAL_ERROR, "モデルの出力が不正です"))


def build_client_config() -> Config:
    """接続と読み取りの待ち時間、再試行なしを明示した botocore の設定を返す。"""
    return Config(
        region_name=BEDROCK_REGION,
        connect_timeout=CONNECT_TIMEOUT_SECONDS,
        read_timeout=READ_TIMEOUT_SECONDS,
        retries={"total_max_attempts": 1, "mode": "standard"},
    )


class BedrockGenerationModel:
    """Bedrock の Converse API を呼ぶ GenerationModel の実装。

    モデル識別子は設定から受け取る（要件 24.4）。``client`` を渡すとそれを使う
    （テストでは botocore の Stubber を付けたクライアントを渡す）。
    一時的な障害（スロットリング、タイムアウト、サービス不可）は ModelUnavailableError にする
    （要件 14.5）。それ以外の呼び出しの失敗とモデルの出力の不正は、retryable ではない
    内部エラー（ApiError、internal_error）にする。
    """

    def __init__(self, model_id: str, client: Any | None = None) -> None:
        self.model_id = model_id
        self._client = client

    def _get_client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("bedrock-runtime", config=build_client_config())
        return self._client

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        proofread = prompt.generation_mode is GenerationMode.PROOFREAD
        system = build_system_prompt(prompt)
        user = build_user_message(prompt, n)
        temperature = PROOFREAD_TEMPERATURE if proofread else GENERATE_TEMPERATURE

        input_tokens = 0
        output_tokens = 0
        for attempt in range(MAX_PARSE_RETRIES + 1):
            text, used_in, used_out = self._converse(system, user, temperature)
            input_tokens += used_in
            output_tokens += used_out
            try:
                data = _load_json_object(text)
                if proofread:
                    body, changes = _parse_proofread(data, prompt.draft_message or "")
                    return ModelOutput(
                        candidates=(),
                        model_id=self.model_id,
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        proofread_body=body,
                        changes=changes,
                    )
                bodies, reflected = _parse_candidates_with_reflections(data, n, prompt)
                return ModelOutput(
                    candidates=bodies,
                    model_id=self.model_id,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    reflected_bullets=reflected,
                )
            except ValueError:
                # 本文は出さず、回数だけ残す（P15）
                logger.warning("モデルの出力を解析できなかった: attempt=%d", attempt + 1)
        raise InvalidModelOutputError()

    def _converse(self, system: str, user: str, temperature: float) -> tuple[str, int, int]:
        """Converse を 1 回呼び、（本文、入力トークン数、出力トークン数）を返す。"""
        try:
            response = self._get_client().converse(
                modelId=self.model_id,
                system=[{"text": system}],
                messages=[{"role": "user", "content": [{"text": user}]}],
                inferenceConfig={"maxTokens": MAX_OUTPUT_TOKENS, "temperature": temperature},
            )
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            logger.error("Bedrock の呼び出しに失敗した: code=%s", code)
            if code in _TRANSIENT_ERROR_CODES:
                raise ModelUnavailableError() from error
            raise ApiError(
                build_error(ErrorCode.INTERNAL_ERROR, "内部エラーが発生しました")
            ) from error
        except (ReadTimeoutError, ConnectionError) as error:
            # 接続・読み取りのタイムアウトと接続の失敗（ConnectTimeoutError を含む）
            logger.error("Bedrock への接続に失敗した: %s", type(error).__name__)
            raise ModelUnavailableError() from error
        except BotoCoreError as error:
            logger.error("Bedrock の呼び出しに失敗した: %s", type(error).__name__)
            raise ApiError(
                build_error(ErrorCode.INTERNAL_ERROR, "内部エラーが発生しました")
            ) from error

        usage = response.get("usage") or {}
        blocks = (response.get("output") or {}).get("message", {}).get("content") or []
        text = "".join(block["text"] for block in blocks if isinstance(block.get("text"), str))
        return text, int(usage.get("inputTokens", 0)), int(usage.get("outputTokens", 0))


# ---------------------------------------------------------------------------
# 出力の解析
# ---------------------------------------------------------------------------


def _load_json_object(text: str) -> dict[str, Any]:
    """モデルの出力から JSON オブジェクトを取り出す。コードブロックや前後の文は許す。"""
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("JSON オブジェクトがありません")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("JSON オブジェクトではありません")
    return data


def _parse_candidates(data: dict[str, Any], n: int) -> tuple[str, ...]:
    """candidates を n 件までの本文に分ける。1 件も無ければ不正とする。"""
    raw = data.get("candidates")
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError("candidates が文字列の配列ではありません")
    bodies = [item.strip() for item in raw if item.strip()]
    if not bodies:
        raise ValueError("candidates が空です")
    return tuple(bodies[:n])


def _parse_candidates_with_reflections(
    data: dict[str, Any], n: int, prompt: Prompt
) -> tuple[tuple[str, ...], tuple[tuple[int, ...] | None, ...]]:
    """candidates を n 件までの本文と、from_bullets の盛り込み済みの要点の番号に分ける。

    要素は本文の文字列、または ``{"body": ..., "reflected_bullets": [...]}`` のオブジェクト。
    番号は 1 から要点の件数までの整数だけを残し、それ以外は捨てる。
    ``reflected_bullets`` がない要素の番号は None（モデルは答えていない）。
    要点がない依頼（generate）では、番号は読まず、空のタプルを返す。
    """
    raw = data.get("candidates")
    if not isinstance(raw, list):
        raise ValueError("candidates が配列ではありません")
    bullet_count = len(prompt.bullet_points or ())
    bodies: list[str] = []
    reflected: list[tuple[int, ...] | None] = []
    for item in raw:
        if isinstance(item, str):
            body, numbers = item, None
        elif isinstance(item, dict) and isinstance(item.get("body"), str):
            body = item["body"]
            numbers = _read_bullet_numbers(item.get("reflected_bullets"), bullet_count)
        else:
            raise ValueError("candidates の要素が文字列でもオブジェクトでもありません")
        if body.strip():
            bodies.append(body.strip())
            reflected.append(numbers)
    if not bodies:
        raise ValueError("candidates が空です")
    if not bullet_count:
        return tuple(bodies[:n]), ()
    return tuple(bodies[:n]), tuple(reflected[:n])


def _read_bullet_numbers(value: Any, bullet_count: int) -> tuple[int, ...] | None:
    """reflected_bullets を、範囲内の整数の昇順の組にする。配列でなければ None。"""
    if not isinstance(value, list):
        return None
    numbers = {
        v
        for v in value
        if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= bullet_count
    }
    return tuple(sorted(numbers))


def _parse_proofread(data: dict[str, Any], draft: str) -> tuple[str, tuple[Change, ...]]:
    """校正後の本文と変更一覧を取り出す。

    位置はモデルに数えさせず、before を原文の先頭から順に探して決める。
    探せない変更があれば変更一覧は空にする（app 層が本文との差分から作り直す、要件 5.6）。
    """
    body = data.get("proofread_body")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("proofread_body が文字列ではありません")
    raw_changes = data.get("changes", [])
    if not isinstance(raw_changes, list):
        raise ValueError("changes が配列ではありません")

    changes: list[Change] = []
    cursor = 0
    for item in raw_changes:
        if not isinstance(item, dict):
            raise ValueError("changes の要素がオブジェクトではありません")
        before, after, reason = item.get("before"), item.get("after"), item.get("reason")
        if not isinstance(before, str) or not isinstance(after, str) or not isinstance(reason, str):
            raise ValueError("changes の項目が不正です")
        try:
            kind = ChangeKind(str(item.get("kind")))
        except ValueError:
            kind = ChangeKind.STYLE
        position = draft.find(before, cursor) if before else -1
        if position < 0:
            return body, ()
        end = position + len(before)
        changes.append(
            Change(
                before=before,
                after=after,
                start=position,
                end=end,
                kind=kind,
                reason=reason[:200] or "表現を整えました",
            )
        )
        cursor = end
    return body, tuple(changes)
