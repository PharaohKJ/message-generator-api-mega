"""proofread_message の後処理を、偽の GenerationModel で確かめる単体テスト。"""

from __future__ import annotations

import pytest

from message_api.app.model_ports import ModelOutput, ModelUnavailableError, Prompt
from message_api.app.proofreading import proofread_message
from message_api.domain.enums import (
    ChangeKind,
    ConsistencyTarget,
    ErrorCode,
    GenerationMode,
    ProofreadLevel,
    WarningKind,
)
from message_api.domain.errors import ApiError
from message_api.domain.models import Change, EventInfo, PlatformProfile, StyleParameters
from message_api.domain.proofread import apply_changes

PROFILE = PlatformProfile(
    max_length=20, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
WIDE = PlatformProfile(
    max_length=100, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters(
    tone="friendly",
    writing_style="polite",
    length="short",
    emoji_amount="none",
    hashtag_count=2,
    output_language="ja",
)


def make_prompt(draft: str = "こんにちわ世界", **kw: object) -> Prompt:
    base: dict[str, object] = {
        "generation_mode": GenerationMode.PROOFREAD,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": STYLE,
        "template_version": "v1",
        "draft_message": draft,
    }
    base.update(kw)
    return Prompt(**base)  # type: ignore[arg-type]


def change(before: str, after: str, start: int, kind: ChangeKind = ChangeKind.TYPO) -> Change:
    return Change(
        before=before,
        after=after,
        start=start,
        end=start + len(before),
        kind=kind,
        reason="理由",
    )


class ScriptedModel:
    """呼び出しごとに用意した出力を返す偽のモデル。"""

    def __init__(self, *outputs: ModelOutput) -> None:
        self.outputs = list(outputs)
        self.prompts: list[Prompt] = []

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        self.prompts.append(prompt)
        return self.outputs.pop(0)


def out(body: str | None, *changes: Change) -> ModelOutput:
    return ModelOutput(
        candidates=(),
        model_id="fake",
        input_tokens=3,
        output_tokens=4,
        proofread_body=body,
        changes=changes,
    )


def ids() -> object:
    counter = iter(range(1, 100))
    return lambda: f"cand-{next(counter)}"


def test_既定は_standard_で_candidate_は1件() -> None:
    model = ScriptedModel(out("こんにちは世界", change("わ", "は", 4)))
    result = proofread_message(model, make_prompt(), new_id=ids())  # type: ignore[arg-type]
    assert result.proofread_level is ProofreadLevel.STANDARD
    assert model.prompts[0].proofread_level is ProofreadLevel.STANDARD
    assert result.candidate.candidate_id == "cand-1"
    assert result.candidate.body == "こんにちは世界"
    assert result.candidate.length == 7
    assert result.candidate.changes is not None and len(result.candidate.changes) == 1
    assert result.warnings == ()


def test_直す箇所なしは本文が同一で変更は0件() -> None:
    model = ScriptedModel(out("こんにちわ世界"))
    result = proofread_message(model, make_prompt())
    assert result.candidate.body == "こんにちわ世界"
    assert result.candidate.changes == ()


def test_整合しない変更一覧は差分から作り直す() -> None:
    bad = change("X", "は", 4)  # before が本文と一致しない
    model = ScriptedModel(out("こんにちは世界", bad))
    result = proofread_message(model, make_prompt())
    changes = result.candidate.changes
    assert changes is not None and len(changes) == 1
    assert apply_changes("こんにちわ世界", changes) == result.candidate.body == "こんにちは世界"


def test_本文が_none_なら変更一覧の適用結果を本文にする() -> None:
    model = ScriptedModel(out(None, change("わ", "は", 4)))
    result = proofread_message(model, make_prompt())
    assert result.candidate.body == "こんにちは世界"


def test_minimal_は範囲外の種別の変更を戻す() -> None:
    changes = (change("わ", "は", 4), change("世界", "ワールド", 5, ChangeKind.STYLE))
    model = ScriptedModel(out("こんにちはワールド", *changes))
    result = proofread_message(model, make_prompt(proofread_level=ProofreadLevel.MINIMAL))
    assert result.proofread_level is ProofreadLevel.MINIMAL
    assert result.candidate.body == "こんにちは世界"
    assert result.candidate.changes == (changes[0],)


def test_standard_は文字数超過でやり直し成功する() -> None:
    long_body = "あ" * 21
    model = ScriptedModel(
        out(long_body, change("こんにちわ世界", long_body, 0, ChangeKind.STYLE)),
        out("こんにちは世界", change("わ", "は", 4)),
    )
    result = proofread_message(model, make_prompt(proofread_level=ProofreadLevel.REWRITE))
    assert len(model.prompts) == 2
    assert result.candidate.body == "こんにちは世界"
    assert result.input_tokens == 6 and result.output_tokens == 8


def test_standard_はやり直しても超過なら_length_limit_unmet() -> None:
    long_body = "あ" * 21
    one = out(long_body, change("こんにちわ世界", long_body, 0, ChangeKind.STYLE))
    model = ScriptedModel(one, one, one)
    with pytest.raises(ApiError) as exc:
        proofread_message(model, make_prompt())
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET
    assert len(model.prompts) == 3


def test_standard_はハッシュタグ超過でも失敗する() -> None:
    body = "#a #b #c"
    one = out(body, change("こんにちわ世界", body, 0, ChangeKind.STYLE))
    model = ScriptedModel(one, one, one)
    with pytest.raises(ApiError) as exc:
        proofread_message(model, make_prompt())
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET


def test_minimal_は文字数超過でも警告つきで成功する() -> None:
    draft = "あ" * 20
    long_change = change("あ", "あい", 0, ChangeKind.TYPO)
    model = ScriptedModel(out("あい" + "あ" * 19, long_change))
    result = proofread_message(model, make_prompt(draft, proofread_level=ProofreadLevel.MINIMAL))
    assert len(model.prompts) == 1
    kinds = [w.kind for w in result.candidate.warnings]
    assert kinds == [WarningKind.LENGTH_EXCEEDED]
    assert result.candidate.warnings[0].details == {"max_length": 20, "actual_length": 21}


def test_minimal_はハッシュタグを削らず警告を付ける() -> None:
    draft = "#a #b #c"
    model = ScriptedModel(out(draft))
    result = proofread_message(model, make_prompt(draft, proofread_level=ProofreadLevel.MINIMAL))
    assert result.candidate.body == draft
    assert result.candidate.hashtags == ("#a", "#b", "#c")
    assert [w.kind for w in result.candidate.warnings] == [WarningKind.HASHTAG_EXCEEDED]


def test_event_info_の照合は候補と_draft_で分かれる() -> None:
    event = EventInfo(url="https://example.com/ok")
    draft = "詳細 https://example.com/old"
    model = ScriptedModel(out("詳細 https://example.com/new"))
    result = proofread_message(model, make_prompt(draft, event_info=event, platform_profile=WIDE))
    assert {w.consistency.target for w in result.candidate.warnings if w.consistency} == {
        ConsistencyTarget.CANDIDATE
    }
    assert {w.consistency.target for w in result.warnings if w.consistency} == {
        ConsistencyTarget.DRAFT_MESSAGE
    }
    assert result.candidate.body == "詳細 https://example.com/new"


def test_event_info_がなければ警告を付けない() -> None:
    model = ScriptedModel(out("詳細 https://example.com/new"))
    result = proofread_message(
        model, make_prompt("詳細 https://example.com/old", platform_profile=WIDE)
    )
    assert result.candidate.warnings == () and result.warnings == ()


def test_モデルの一時障害はそのまま伝わる() -> None:
    class Down:
        def generate(self, prompt: Prompt, n: int) -> ModelOutput:
            raise ModelUnavailableError()

    with pytest.raises(ModelUnavailableError):
        proofread_message(Down(), make_prompt())


def test_proofread_以外や_draft_なしは_value_error() -> None:
    model = ScriptedModel()
    with pytest.raises(ValueError):
        proofread_message(model, make_prompt(generation_mode=GenerationMode.GENERATE))
    with pytest.raises(ValueError):
        proofread_message(model, make_prompt(draft_message=None))


def test_プロジェクトの関連_url_は候補と_draft_のどちらでも不一致にならない() -> None:
    from message_api.domain.models import ProjectContext, RelatedUrl

    event = EventInfo(url="https://example.com/ok")
    project = ProjectContext(related_urls=(RelatedUrl("公式", "https://example.com/site"),))
    draft = "詳細 https://example.com/ok https://example.com/site"
    model = ScriptedModel(out(draft))
    prompt = make_prompt(draft, event_info=event, platform_profile=WIDE, project_context=project)
    result = proofread_message(model, prompt)
    assert result.candidate.warnings == ()
    assert result.warnings == ()
