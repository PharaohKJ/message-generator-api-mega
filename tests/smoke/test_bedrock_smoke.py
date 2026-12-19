"""実 Bedrock に対するスモークテスト（タスク 13.2）。

通常の pytest では実行しない。次の両方がそろったときだけ実行する。
- 環境変数 ``MESSAGE_API_SMOKE=1``
- AWS の認証情報（default プロファイルなど。boto3 が解決できること）

実行: ``MESSAGE_API_SMOKE=1 pytest tests/smoke -m smoke -s``
呼び出しは全体で十数回。応答の例は ``-s`` で標準出力に出す。
アサーションは文章の質に依存させず、件数・長さ・必須語・警告の有無・JSON の解析可否を見る。

moto の ``mock_aws`` は環境変数の認証情報を偽の値に差し替えるため、Bedrock のクライアントは
mock の外で、解決済みの認証情報を明示して作る。
"""

from __future__ import annotations

import json
import os
from typing import Any

import boto3
import pytest
from moto.core.models import botocore_stubber

from message_api.api.app import create_app
from message_api.api.handler import build_dispatcher
from message_api.app.model_ports import Prompt
from message_api.domain.counting import count_text_length
from message_api.domain.enums import ChangeKind, GenerationMode, ProofreadLevel
from message_api.domain.models import Change, EventInfo, PlatformProfile, StyleParameters
from message_api.domain.proofread import apply_changes, validate_changes
from message_api.infra.bedrock_model import (
    BEDROCK_REGION,
    BedrockGenerationModel,
    build_client_config,
)
from message_api.infra.model_factory import build_generation_model
from tests.integration.test_generation_flow import ENVIRON, FakeSecrets, FakeSsm, authorizer
from tests.integration.test_job_repository import table  # noqa: F401
from tests.unit.test_api_routing import make_event

MODEL_ID = os.environ.get("MESSAGE_API_SMOKE_MODEL_ID", "amazon.nova-lite-v1:0")


def _skip_reason() -> str | None:
    if os.environ.get("MESSAGE_API_SMOKE") != "1":
        return "実 Bedrock のスモークテストは MESSAGE_API_SMOKE=1 のときだけ実行する"
    try:
        credentials = boto3.Session().get_credentials()
    except Exception as error:  # 認証情報の解決そのものに失敗した場合
        return f"AWS 認証情報を解決できない: {type(error).__name__}"
    if credentials is None:
        return "AWS 認証情報がないため skip する"
    return None


_REASON = _skip_reason()
pytestmark = [
    pytest.mark.smoke,
    pytest.mark.skipif(_REASON is not None, reason=_REASON or ""),
]

PROFILE = PlatformProfile(
    max_length=140, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters("friendly", "polite", "short", "few", 1, "ja")
EVENT = EventInfo(
    event_name="春の音楽祭", venue="中央公園", summary="地元バンドが出演する無料の野外ライブ"
)


def _real_client() -> Any:
    """mock の外で、解決済みの認証情報を明示した Bedrock のクライアントを作る。"""
    frozen = boto3.Session().get_credentials().get_frozen_credentials()  # type: ignore[union-attr]
    client = boto3.client(
        "bedrock-runtime",
        config=build_client_config(),
        region_name=BEDROCK_REGION,
        aws_access_key_id=frozen.access_key,
        aws_secret_access_key=frozen.secret_key,
        aws_session_token=frozen.token,
    )
    # moto はこのクライアントの送信も横取りする（converse は未実装）。実 Bedrock に送るため外す。
    client.meta.events.unregister("before-send", botocore_stubber)
    return client


@pytest.fixture(scope="module")
def client() -> Any:
    return _real_client()


@pytest.fixture(scope="module")
def model(client: Any) -> BedrockGenerationModel:
    return BedrockGenerationModel(MODEL_ID, client=client)


def _prompt(**kwargs: Any) -> Prompt:
    base: dict[str, Any] = {
        "generation_mode": GenerationMode.GENERATE,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": STYLE,
        "template_version": "v1",
        "event_info": EVENT,
    }
    base.update(kwargs)
    return Prompt(**base)


def _show(label: str, *texts: str) -> None:
    print(f"\n[smoke] {label}")
    for text in texts:
        print(f"  - {text}")


# ---- BedrockGenerationModel を直接呼ぶ ----


def test_generate_はイベント名を含む_n_件で文字数内(model: BedrockGenerationModel) -> None:
    output = model.generate(_prompt(), 2)

    _show("generate", *output.candidates)
    assert len(output.candidates) == 2
    assert all("春の音楽祭" in body for body in output.candidates)
    assert all(count_text_length(body, PROFILE) <= PROFILE.max_length for body in output.candidates)
    assert output.input_tokens > 0 and output.output_tokens > 0


def test_generate_はスタイルの追加指定を反映する(model: BedrockGenerationModel) -> None:
    output = model.generate(_prompt(style_instruction="文末を必ず「です」で終える"), 1)

    _show("generate + style_instruction", *output.candidates)
    assert len(output.candidates) == 1
    assert "春の音楽祭" in output.candidates[0]


def test_from_bullets_は箇条書きの語を反映する(model: BedrockGenerationModel) -> None:
    output = model.generate(
        _prompt(
            generation_mode=GenerationMode.FROM_BULLETS,
            event_info=None,
            bullet_points=("新商品のコーヒー豆を発売", "価格は 980 円", "店頭で試飲できる"),
        ),
        2,
    )

    _show("from_bullets", *output.candidates)
    assert len(output.candidates) == 2
    for body in output.candidates:
        assert "980" in body
        assert count_text_length(body, PROFILE) <= PROFILE.max_length


def test_proofread_は変更一覧が本文と整合する(model: BedrockGenerationModel) -> None:
    draft = "明日のイベントわ１０時から始まります。お気軽にご参加くださいませ。"
    output = model.generate(
        _prompt(
            generation_mode=GenerationMode.PROOFREAD,
            event_info=None,
            draft_message=draft,
            proofread_level=ProofreadLevel.MINIMAL,
        ),
        1,
    )

    _show("proofread", output.proofread_body or "", *[repr(c) for c in output.changes])
    assert output.proofread_body
    # 変更一覧は空（app 層が差分から作り直す）か、原文と校正後の本文に整合する
    if output.changes:
        validate_changes(draft, output.changes, output.proofread_body)


def test_同一リクエストで_json_が安定して解析できる(model: BedrockGenerationModel) -> None:
    for _ in range(3):
        output = model.generate(_prompt(), 2)
        assert len(output.candidates) == 2
        assert all(body.strip() for body in output.candidates)


# ---- API 全体（Dispatcher、moto の DynamoDB、実 Bedrock） ----


def _bedrock_app(table: Any, client: Any) -> Any:  # noqa: F811
    environ = {**ENVIRON, "MESSAGE_API_MODEL": "bedrock", "MESSAGE_API_MODEL_ID": MODEL_ID}
    model = build_generation_model(environ)
    assert isinstance(model, BedrockGenerationModel)
    model._client = client  # mock_aws の中で作らせない（偽の認証情報を避ける）
    dispatcher = build_dispatcher(
        environ,
        ssm_client=FakeSsm(),
        secrets_client=FakeSecrets(),
        dynamodb=boto3.resource("dynamodb", region_name="ap-northeast-1"),
        model=model,
    )
    return create_app(dispatcher)


def _post(app: Any, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    event = make_event("POST", "/v1/generation-jobs", body=body, authorizer=authorizer())
    result = app.resolve(event, None)
    return result["statusCode"], json.loads(result["body"])


def test_api_全体で生成_箇条書き_校正が通る(table: Any, client: Any) -> None:  # noqa: F811
    app = _bedrock_app(table, client)
    common = {"owner_id": "owner-1", "platform": "x"}

    status, generated = _post(
        app,
        {
            **common,
            "generation_mode": "generate",
            "idempotency_key": "smoke-gen",
            "event_info": {"event_name": "春の音楽祭", "venue": "中央公園"},
            "candidate_count": 2,
        },
    )
    _show("API generate", *[c["body"] for c in generated.get("candidates", [])])
    assert status == 200 and generated["status"] == "succeeded", generated
    assert len(generated["candidates"]) == 2
    assert all("春の音楽祭" in c["body"] for c in generated["candidates"])
    assert generated["warnings"] == []

    status, bullets = _post(
        app,
        {
            **common,
            "generation_mode": "from_bullets",
            "idempotency_key": "smoke-bullets",
            "bullet_points": ["新商品のコーヒー豆を発売", "価格は 980 円"],
            "candidate_count": 2,
        },
    )
    _show("API from_bullets", *[c["body"] for c in bullets.get("candidates", [])])
    assert status == 200, bullets
    assert len(bullets["candidates"]) == 2
    assert all(len(c["bullet_reflections"]) == 2 for c in bullets["candidates"])

    draft = "明日のイベントわ１０時から始まります。お気軽にご参加くださいませ。"
    status, proof = _post(
        app,
        {
            **common,
            "generation_mode": "proofread",
            "idempotency_key": "smoke-proof",
            "draft_message": draft,
            "proofread_level": "minimal",
        },
    )
    assert status == 200, proof
    [candidate] = proof["candidates"]
    _show("API proofread", candidate["body"], *[str(c) for c in candidate["changes"]])
    # モデルが稀に無修正で返す（実測 1/20 程度）ので「変わること」は要求しない。
    # 変更一覧を原文に適用すると校正後の本文になる、という整合だけを見る。
    assert candidate["body"]
    changes = [
        Change(
            before=c["before"],
            after=c["after"],
            start=c["start"],
            end=c["end"],
            kind=ChangeKind(c["kind"]),
            reason=c["reason"],
        )
        for c in candidate["changes"]
    ]
    assert apply_changes(draft, changes) == candidate["body"]
