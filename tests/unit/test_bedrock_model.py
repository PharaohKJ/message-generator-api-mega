"""BedrockGenerationModel（infra/bedrock_model.py）のテスト。botocore の Stubber を使う。"""

from __future__ import annotations

import json
import logging
from typing import Any

import boto3
import pytest
from botocore.exceptions import ConnectTimeoutError, ReadTimeoutError
from botocore.stub import Stubber

from message_api.app.model_ports import ModelUnavailableError, Prompt
from message_api.domain.enums import ChangeKind, ErrorCode, GenerationMode, ProofreadLevel
from message_api.domain.errors import ApiError
from message_api.domain.models import PlatformProfile, StyleParameters
from message_api.domain.proofread import validate_changes
from message_api.infra.bedrock_model import (
    BEDROCK_REGION,
    READ_TIMEOUT_SECONDS,
    BedrockGenerationModel,
    InvalidModelOutputError,
    build_client_config,
)
from message_api.infra.prompt_builder import build_system_prompt, build_user_message
from tests.unit.prompt_support import make_prompt as make_context_prompt

MODEL_ID = "amazon.nova-lite-v1:0"
PROFILE = PlatformProfile(
    max_length=140, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters("friendly", "polite", "short", "few", 2, "ja")
SECRET = "秘密の下書きABC"


def make_prompt(**kwargs: Any) -> Prompt:
    base: dict[str, Any] = {"platform_profile": PROFILE, "style_parameters": STYLE}
    base.update(kwargs)
    return make_context_prompt(**base)


def make_model() -> tuple[BedrockGenerationModel, Stubber]:
    client = boto3.client(
        "bedrock-runtime",
        config=build_client_config(),
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    return BedrockGenerationModel(MODEL_ID, client=client), Stubber(client)


def converse_response(text: str, input_tokens: int = 10, output_tokens: int = 20) -> dict[str, Any]:
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text}]}},
        "stopReason": "end_turn",
        "usage": {
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
            "totalTokens": input_tokens + output_tokens,
        },
        "metrics": {"latencyMs": 1},
    }


def test_generate_returns_candidates_and_tokens() -> None:
    model, stubber = make_model()
    body = json.dumps({"candidates": ["案A", "案B"]}, ensure_ascii=False)
    stubber.add_response("converse", converse_response(body, 11, 22))
    with stubber:
        output = model.generate(make_prompt(), 2)
    assert output.candidates == ("案A", "案B")
    assert output.model_id == MODEL_ID
    assert (output.input_tokens, output.output_tokens) == (11, 22)
    assert output.proofread_body is None


def test_generate_splits_to_n_and_accepts_code_fence() -> None:
    model, stubber = make_model()
    text = '説明です\n```json\n{"candidates": ["1", " 2 ", "", "3", "4"]}\n```'
    stubber.add_response("converse", converse_response(text))
    with stubber:
        output = model.generate(make_prompt(), 3)
    assert output.candidates == ("1", "2", "3")


def test_prompt_contains_inputs_and_constraints() -> None:
    model, stubber = make_model()
    stubber.add_response("converse", converse_response('{"candidates": ["a"]}'))
    prompt = make_prompt(
        bullet_points=("要点その1",),
        previous_bodies=("既出の案",),
        reference_bodies=("参考の文",),
        additional_instruction="もっと短く",
        rewrite_target_body="書き直す案",
    )
    captured: dict[str, Any] = {}
    client = model._get_client()
    client.meta.events.register(
        "provide-client-params.bedrock-runtime.Converse",
        lambda params, **_: captured.update(params),
    )
    with stubber:
        model.generate(prompt, 1)
    user = captured["messages"][0]["content"][0]["text"]
    system = captured["system"][0]["text"]
    for expected in (
        "開催を告知する",
        "要点その1",
        "既出の案",
        "参考の文",
        "もっと短く",
        "書き直す案",
    ):
        assert expected in user
    assert "140" in system and "x" in system
    assert "春の祭り" in system  # 背景資料（Project 名）は system プロンプトに入る
    assert "開催を告知する" not in system
    assert captured["modelId"] == MODEL_ID


def test_invalid_json_is_retried_once_and_tokens_are_summed() -> None:
    model, stubber = make_model()
    stubber.add_response("converse", converse_response("JSON ではない", 5, 6))
    stubber.add_response("converse", converse_response('{"candidates": ["ok"]}', 7, 8))
    with stubber:
        output = model.generate(make_prompt(), 1)
    assert output.candidates == ("ok",)
    assert (output.input_tokens, output.output_tokens) == (12, 14)


def test_invalid_json_twice_is_non_retryable_internal_error() -> None:
    model, stubber = make_model()
    stubber.add_response("converse", converse_response("だめ"))
    stubber.add_response("converse", converse_response('{"candidates": []}'))
    with stubber, pytest.raises(InvalidModelOutputError) as info:
        model.generate(make_prompt(), 1)
    assert not isinstance(info.value, ModelUnavailableError)
    assert info.value.error.error_code is ErrorCode.INTERNAL_ERROR
    assert info.value.error.retryable is False


@pytest.mark.parametrize(
    "code",
    [
        "ThrottlingException",
        "ModelTimeoutException",
        "ServiceUnavailableException",
        "InternalServerException",
    ],
)
def test_transient_errors_are_retryable(code: str) -> None:
    model, stubber = make_model()
    stubber.add_client_error("converse", service_error_code=code)
    with stubber, pytest.raises(ModelUnavailableError) as info:
        model.generate(make_prompt(), 1)
    assert info.value.error.error_code is ErrorCode.MODEL_UNAVAILABLE
    assert info.value.error.retryable is True


@pytest.mark.parametrize(
    "code", ["ValidationException", "AccessDeniedException", "ResourceNotFoundException"]
)
def test_permanent_errors_are_non_retryable_internal_errors(code: str) -> None:
    model, stubber = make_model()
    stubber.add_client_error("converse", service_error_code=code)
    with stubber, pytest.raises(ApiError) as info:
        model.generate(make_prompt(), 1)
    assert not isinstance(info.value, ModelUnavailableError)
    assert info.value.error.error_code is ErrorCode.INTERNAL_ERROR
    assert info.value.error.retryable is False


@pytest.mark.parametrize(
    "error",
    [
        ReadTimeoutError(endpoint_url="https://example.invalid"),
        ConnectTimeoutError(endpoint_url="https://example.invalid"),
    ],
)
def test_network_timeouts_are_retryable(error: Exception) -> None:
    class FailingClient:
        def converse(self, **_: Any) -> Any:
            raise error

    model = BedrockGenerationModel(MODEL_ID, client=FailingClient())
    with pytest.raises(ModelUnavailableError):
        model.generate(make_prompt(), 1)


def test_client_config_is_shorter_than_sync_timeout() -> None:
    config = build_client_config()
    assert config.region_name == BEDROCK_REGION == "ap-northeast-1"
    assert config.read_timeout == READ_TIMEOUT_SECONDS < 25
    assert config.retries == {"total_max_attempts": 1, "mode": "standard"}


def test_user_content_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    model, stubber = make_model()
    stubber.add_response("converse", converse_response("壊れた出力" + SECRET))
    stubber.add_client_error("converse", service_error_code="ThrottlingException")
    with caplog.at_level(logging.DEBUG), stubber, pytest.raises(ModelUnavailableError):
        model.generate(make_prompt(bullet_points=(SECRET,)), 1)
    assert SECRET not in caplog.text


def proofread_prompt(draft: str, **kwargs: Any) -> Prompt:
    return make_prompt(
        generation_mode=GenerationMode.PROOFREAD,
        draft_message=draft,
        proofread_level=ProofreadLevel.STANDARD,
        **kwargs,
    )


def test_proofread_returns_body_and_located_changes() -> None:
    draft = "こんにちわ、今日はいい天気ですね。こんにちわ。"
    payload = {
        "proofread_body": "こんにちは、今日はいい天気ですね。こんにちは。",
        "changes": [
            {"before": "こんにちわ", "after": "こんにちは", "kind": "typo", "reason": "誤字"},
            {"before": "こんにちわ", "after": "こんにちは", "kind": "notation", "reason": "表記"},
        ],
    }
    model, stubber = make_model()
    stubber.add_response(
        "converse", converse_response(json.dumps(payload, ensure_ascii=False), 3, 4)
    )
    with stubber:
        output = model.generate(proofread_prompt(draft), 1)
    assert output.candidates == ()
    assert output.proofread_body == payload["proofread_body"]
    assert [c.kind for c in output.changes] == [ChangeKind.TYPO, ChangeKind.NOTATION]
    validate_changes(draft, output.changes, output.proofread_body)
    assert (output.input_tokens, output.output_tokens) == (3, 4)


def test_proofread_unlocatable_change_yields_empty_changes() -> None:
    payload = {
        "proofread_body": "直した本文",
        "changes": [{"before": "存在しない", "after": "x", "kind": "typo", "reason": "r"}],
    }
    model, stubber = make_model()
    stubber.add_response("converse", converse_response(json.dumps(payload, ensure_ascii=False)))
    with stubber:
        output = model.generate(proofread_prompt("元の本文"), 1)
    assert output.proofread_body == "直した本文"
    assert output.changes == ()


def test_correction_notes_are_added_to_prompt() -> None:
    text = build_user_message(make_prompt(correction_notes=("日時を直す",)), 1)
    assert "## 直してほしい点（必ず直す）\n- 日時を直す" in text


@pytest.mark.parametrize(
    ("explicit", "expected"),
    [(False, "下書きにあるハッシュタグは削除せず"), (True, "ハッシュタグの数: 2 個")],
)
def test_proofread_keeps_existing_hashtags_unless_count_is_explicit(
    explicit: bool, expected: str
) -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.PROOFREAD,
        draft_message="下書き",
        hashtag_count_explicit=explicit,
    )
    assert expected in build_system_prompt(prompt)


def _bullets_prompt() -> Prompt:
    return make_prompt(
        generation_mode=GenerationMode.FROM_BULLETS, bullet_points=("要点A", "要点B", "要点C")
    )


def test_from_bullets_asks_for_reflected_bullets_and_reads_them() -> None:
    assert "reflected_bullets" in build_system_prompt(_bullets_prompt())
    assert "reflected_bullets" not in build_system_prompt(make_prompt())
    model, stubber = make_model()
    body = json.dumps(
        {
            "candidates": [
                {"body": "案A", "reflected_bullets": [3, 1, 1, 9, 0, "x", True]},
                {"body": "案B"},
                "案C",
            ]
        },
        ensure_ascii=False,
    )
    stubber.add_response("converse", converse_response(body))
    with stubber:
        output = model.generate(_bullets_prompt(), 3)
    assert output.candidates == ("案A", "案B", "案C")
    assert output.reflected_bullets == ((1, 3), None, None)


def test_generate_mode_ignores_reflected_bullets() -> None:
    model, stubber = make_model()
    body = json.dumps({"candidates": [{"body": "案A", "reflected_bullets": [1]}]})
    stubber.add_response("converse", converse_response(body))
    with stubber:
        output = model.generate(make_prompt(), 1)
    assert output.candidates == ("案A",)
    assert output.reflected_bullets == ()


def test_malformed_candidate_objects_are_retried_then_rejected() -> None:
    model, stubber = make_model()
    bad = json.dumps({"candidates": [{"text": "案A"}]})
    stubber.add_response("converse", converse_response(bad))
    stubber.add_response("converse", converse_response(bad))
    with stubber, pytest.raises(InvalidModelOutputError):
        model.generate(_bullets_prompt(), 1)
