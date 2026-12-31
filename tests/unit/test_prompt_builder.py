"""system プロンプトとユーザーメッセージの組み立て（infra/prompt_builder.py）のテスト。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

import boto3
from botocore.stub import Stubber

from message_api.app.model_ports import Prompt
from message_api.domain.context import assemble_context
from message_api.domain.enums import GenerationMode, ProofreadLevel
from message_api.domain.models import (
    Document,
    Event,
    InfoItem,
    PlatformProfile,
    Project,
    StyleParameters,
)
from message_api.infra.bedrock_model import BedrockGenerationModel, build_client_config
from message_api.infra.prompt_builder import (
    build_system_prompt,
    build_user_message,
    escape_attribute,
    escape_text,
)

NOW = datetime(2026, 4, 1, 9, 0, tzinfo=UTC)
JST = timezone(timedelta(hours=9))
PROFILE = PlatformProfile(
    max_length=280, count_method="x_weighted", max_hashtags=10, url_count_method="x_fixed_23"
)
STYLE = StyleParameters("friendly", "polite", "short", "few", 2, "ja")


def info(key: str, value: str) -> InfoItem:
    return InfoItem(key, value, NOW, NOW)


def document(title: str, body: str, minutes: int = 0) -> Document:
    when = NOW + timedelta(minutes=minutes)
    return Document(f"doc_{title}", title, body, when, when)


PROJECT = Project("prj_1", "音楽祭", (), 1, NOW, NOW)
EVENT = Event(
    "evt_1", "prj_1", "春の演奏会", datetime(2026, 5, 10, 19, 0, tzinfo=JST), None, (), 1, NOW, NOW
)


def make_prompt(
    *, event: bool = True, budget: int = 12_000, language: str = "ja", **kwargs: Any
) -> Prompt:
    context = assemble_context(
        PROJECT,
        EVENT if event else None,
        [info("会場", "中央公園")],
        [info("参加費", "無料"), info("開催日", "2026-05-10")],
        [document("説明文", "毎年開催しています")],
        [document("概要", "春の夜の演奏会です")],
        budget_chars=budget,
        output_language=language,
    )
    base: dict[str, Any] = {
        "generation_mode": GenerationMode.GENERATE,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": replace(STYLE, output_language=language),
        "template_version": "v2",
        "instruction": "開催の告知をする",
        "context": context,
        "today": date(2026, 5, 1),
    }
    base.update(kwargs)
    return Prompt(**base)


def test_system_prompt_order_is_constraints_rules_format_then_background() -> None:
    text = build_system_prompt(make_prompt())
    constraints = text.index("次の制約を必ず守ってください。")
    rules = text.index("規則:")
    output_format = text.index('{"candidates"')
    background = text.index("<background today")
    assert constraints < rules < output_format < background
    assert text.rstrip().endswith("</background>")


def test_system_prompt_has_today_with_weekday() -> None:
    assert '<background today="2026-05-01 (金)">' in build_system_prompt(make_prompt())


def test_出力言語が_en_なら背景資料の曜日はすべて英語の表記になる() -> None:
    """今日の日付、Event の日時、Info の日付の注記が、同じ出力言語の表記になる。"""
    text = build_system_prompt(make_prompt(language="en"))
    assert '<background today="2026-05-01 (Fri)">' in text
    assert 'starts_at="2026-05-10 (Sun) 19:00 (+09:00)"' in text
    assert '<info key="開催日">2026-05-10 (Sun)</info>' in text
    assert "(日)" not in text and "(金)" not in text


def test_system_prompt_lists_project_and_event_materials_info_before_documents() -> None:
    text = build_system_prompt(make_prompt())
    project = text[text.index("<project") : text.index("</project>")]
    event = text[text.index("<event") : text.index("</event>")]
    assert project.index('<info key="会場">中央公園</info>') < project.index(
        '<document title="説明文">'
    )
    assert event.index('<info key="参加費">無料</info>') < event.index('<document title="概要">')
    # 日付だけの Info の値には曜日が添えられる
    assert '<info key="開催日">2026-05-10 (日)</info>' in event
    assert 'starts_at="2026-05-10 (日) 19:00 (+09:00)"' in text


def test_system_prompt_without_event_has_no_event_tag() -> None:
    text = build_system_prompt(make_prompt(event=False))
    assert "<event" not in text
    assert "<project" in text


def test_system_prompt_excludes_instruction_and_inputs() -> None:
    prompt = make_prompt(
        instruction="指示の秘密の文字列",
        bullet_points=("要点の文字列",),
        reference_bodies=("参考の文字列",),
        previous_bodies=("既出の文字列",),
    )
    text = build_system_prompt(prompt)
    for secret in ("指示の秘密の文字列", "要点の文字列", "参考の文字列", "既出の文字列"):
        assert secret not in text


def test_values_are_escaped() -> None:
    context = assemble_context(
        Project("prj_1", 'A"<B>&', (), 1, NOW, NOW),
        None,
        [info('k"ey', "</info><b>&")],
        [],
        [document("t<>", "</document>")],
        [],
        output_language="ja",
    )
    text = build_system_prompt(make_prompt(context=context))
    assert '<project name="A&quot;&lt;B&gt;&amp;">' in text
    assert '<info key="k&quot;ey">&lt;/info&gt;&lt;b&gt;&amp;</info>' in text
    assert '<document title="t&lt;&gt;">&lt;/document&gt;</document>' in text
    assert text.count("</background>") == 1


def test_escape_functions() -> None:
    assert escape_text('&<>"') == '&amp;&lt;&gt;"'
    assert escape_attribute('&<>"') == "&amp;&lt;&gt;&quot;"


def test_truncation_rule_line_only_when_truncated() -> None:
    assert "省略されている" not in build_system_prompt(make_prompt())
    narrow = make_prompt(budget=60)
    assert narrow.context is not None and narrow.context.truncated
    assert "省略されている" in build_system_prompt(narrow)


def test_proofread_system_prompt_has_level_and_fact_rule() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.PROOFREAD,
        proofread_level=ProofreadLevel.MINIMAL,
        draft_message="下書き",
    )
    text = build_system_prompt(prompt)
    assert "校正の水準: minimal" in text
    assert "proofread_body" in text
    assert "下書きにない事実を足さない" in text


def test_user_message_sections_in_order() -> None:
    prompt = make_prompt(
        additional_instruction="もっと短く\n語尾をやわらかく",
        bullet_points=("要点1", "要点2"),
        reference_bodies=("参考A",),
        previous_bodies=("既出A", "既出B"),
        correction_notes=("日時を直す",),
        rewrite_target_body="書き直す案",
    )
    text = build_user_message(prompt, 3)
    titles = [line for line in text.splitlines() if line.startswith("## ")]
    assert titles == [
        "## 指示",
        "## 書きたい要点",
        "## 参考にする文（口調や構成の参考。内容は写さない）",
        "## すでに出した案（同じ文面を出さない）",
        "## 書き直す対象の案",
        "## 直してほしい点（必ず直す）",
        "## 作る件数",
    ]
    assert "開催の告知をする\nもっと短く\n語尾をやわらかく" in text
    assert "- 要点1\n- 要点2" in text
    assert "1. 既出A\n2. 既出B" in text
    assert "3 件" in text


def test_user_message_for_proofread_has_draft_and_no_count() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.PROOFREAD, draft_message="これは下書き", instruction=None
    )
    text = build_user_message(prompt, 1)
    assert "## 下書き\nこれは下書き" in text
    assert "## 指示" not in text
    assert "## 作る件数" not in text


def test_bedrock_model_sends_new_prompt_when_context_given() -> None:
    client = boto3.client(
        "bedrock-runtime",
        config=build_client_config(),
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    stubber = Stubber(client)
    response = {
        "output": {
            "message": {"role": "assistant", "content": [{"text": '{"candidates": ["案"]}'}]}
        },
        "stopReason": "end_turn",
        "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        "metrics": {"latencyMs": 1},
    }
    prompt = make_prompt()
    stubber.add_response(
        "converse",
        response,
        expected_params={
            "modelId": "m",
            "system": [{"text": build_system_prompt(prompt)}],
            "messages": [{"role": "user", "content": [{"text": build_user_message(prompt, 1)}]}],
            "inferenceConfig": {"maxTokens": 2048, "temperature": 0.8},
        },
    )
    with stubber:
        output = BedrockGenerationModel("m", client=client).generate(prompt, 1)
    assert output.candidates == ("案",)
