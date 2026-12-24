"""generate_candidates の後処理を、偽の GenerationModel で確かめる単体テスト。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from message_api.app.generation import (
    apply_fixed_hashtags,
    default_reflection_judge,
    extract_hashtags,
    generate_candidates,
    hashtag_limit_for,
)
from message_api.app.model_ports import ModelOutput, ModelUnavailableError, Prompt
from message_api.domain.enums import (
    ConsistencyKind,
    ErrorCode,
    GenerationMode,
    ReflectionStatus,
    WarningKind,
)
from message_api.domain.errors import ApiError
from message_api.domain.models import EventInfo, PlatformProfile, StyleParameters

PROFILE = PlatformProfile(
    max_length=20, count_method="code_points", max_hashtags=2, url_count_method="actual"
)
STYLE = StyleParameters(
    tone="friendly",
    writing_style="polite",
    length="short",
    emoji_amount="none",
    hashtag_count=5,
    output_language="ja",
)


def make_prompt(**kw: object) -> Prompt:
    base: dict[str, object] = {
        "generation_mode": GenerationMode.GENERATE,
        "platform_id": "x",
        "platform_profile": PROFILE,
        "style_parameters": STYLE,
        "template_version": "v1",
    }
    base.update(kw)
    return Prompt(**base)  # type: ignore[arg-type]


class ScriptedModel:
    """呼び出しごとに用意した本文の一覧を返す偽のモデル。"""

    def __init__(self, *rounds: list[str]) -> None:
        self.rounds = list(rounds)
        self.calls: list[tuple[Prompt, int]] = []

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        self.calls.append((prompt, n))
        bodies = self.rounds.pop(0) if self.rounds else []
        return ModelOutput(
            candidates=tuple(bodies), model_id="fake", input_tokens=1, output_tokens=2
        )


def counter() -> Callable[[], str]:
    state = {"i": 0}

    def _new() -> str:
        state["i"] += 1
        return f"cand_{state['i']}"

    return _new


def test_extract_hashtags_in_order_and_ignores_url_fragment() -> None:
    assert extract_hashtags("a #b https://x/#c #日本語 &#12") == ("#b", "#日本語")


def test_all_pass_returns_n_with_metadata() -> None:
    model = ScriptedModel(["案1 #a", "案2", "案3"])
    result = generate_candidates(model, make_prompt(), 3, new_id=counter())
    assert [c.candidate_id for c in result.candidates] == ["cand_1", "cand_2", "cand_3"]
    assert result.candidates[0].hashtags == ("#a",)
    assert result.candidates[0].length == len("案1 #a")
    assert all(c.warnings == () and c.bullet_reflections is None for c in result.candidates)
    assert result.warnings == ()
    assert (result.model_id, result.input_tokens, result.output_tokens) == ("fake", 1, 2)
    assert len(model.calls) == 1


def test_too_long_removed_and_regenerated_in_one_call() -> None:
    long = "あ" * 21
    model = ScriptedModel([long, "案2", long], ["案3", "案4"])
    result = generate_candidates(model, make_prompt(), 3, new_id=counter())
    assert [c.body for c in result.candidates] == ["案2", "案3", "案4"]
    assert [n for _, n in model.calls] == [3, 2]
    assert result.warnings == ()
    assert result.input_tokens == 2 and result.output_tokens == 4


def test_hashtag_limit_uses_min_of_style_and_platform() -> None:
    model = ScriptedModel(["#a #b #c", "#a #b", "x"])
    result = generate_candidates(model, make_prompt(), 2, new_id=counter())
    assert [c.body for c in result.candidates] == ["#a #b", "x"]
    style = StyleParameters(**{**STYLE.to_dict(), "hashtag_count": 1})
    model = ScriptedModel(["#a #b", "#a"])
    result = generate_candidates(model, make_prompt(style_parameters=style), 1)
    assert [c.body for c in result.candidates] == ["#a"]


def test_duplicates_within_job_and_previous_removed() -> None:
    model = ScriptedModel(["既出", "新1", " 新1 "], ["新2"])
    result = generate_candidates(
        model, make_prompt(), 3, previous_bodies=["既出"], new_id=counter()
    )
    assert [c.body for c in result.candidates] == ["新1", "新2"]
    assert result.warnings and result.warnings[0].kind is WarningKind.DUPLICATE_SHORTFALL
    # 再生成の指示には、残した本文も既出の案として含む
    assert model.calls[1][0].previous_bodies == ("既出", "新1")
    assert model.calls[1][1] == 2


def test_at_most_two_retry_rounds_and_length_shortfall_warning() -> None:
    long = "あ" * 21
    model = ScriptedModel(["ok", long, long], [long, long], [long, long])
    result = generate_candidates(model, make_prompt(), 3)
    assert len(model.calls) == 3
    assert [n for _, n in model.calls] == [3, 2, 2]
    assert len(result.candidates) == 1
    (warning,) = result.warnings
    assert warning.kind is WarningKind.LENGTH_SHORTFALL
    assert warning.details is not None and warning.details["shortfall"] == 2


def test_count_invariant_with_both_shortfalls() -> None:
    long = "あ" * 21
    model = ScriptedModel(["ok", long, "既出"], [], [])
    result = generate_candidates(model, make_prompt(), 3, previous_bodies=["既出"])
    shortfalls = sum(
        w.details["shortfall"]
        for w in result.warnings
        if w.details is not None and "shortfall" in w.details
    )
    assert len(result.candidates) + shortfalls == 3
    assert {w.kind for w in result.warnings} == {
        WarningKind.LENGTH_SHORTFALL,
        WarningKind.DUPLICATE_SHORTFALL,
    }


def test_no_candidate_length_limit_unmet() -> None:
    long = "あ" * 21
    model = ScriptedModel([long], [long], [long])
    with pytest.raises(ApiError) as exc:
        generate_candidates(model, make_prompt(), 1)
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET
    assert exc.value.error.retryable is False


def test_no_candidate_no_new_candidate() -> None:
    model = ScriptedModel(["既出"], ["既出"], ["既出"])
    with pytest.raises(ApiError) as exc:
        generate_candidates(model, make_prompt(), 1, previous_bodies=["既出"])
    assert exc.value.error.error_code is ErrorCode.NO_NEW_CANDIDATE


def test_length_limit_unmet_wins_when_both_causes() -> None:
    long = "あ" * 21
    model = ScriptedModel([long, "既出"], ["既出"], ["既出"])
    with pytest.raises(ApiError) as exc:
        generate_candidates(model, make_prompt(), 2, previous_bodies=["既出"])
    assert exc.value.error.error_code is ErrorCode.LENGTH_LIMIT_UNMET


def test_model_unavailable_propagates() -> None:
    class Down:
        def generate(self, prompt: Prompt, n: int) -> ModelOutput:
            raise ModelUnavailableError()

    with pytest.raises(ModelUnavailableError):
        generate_candidates(Down(), make_prompt(), 1)


def test_from_bullets_reflections_count_order_and_custom_judge() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.FROM_BULLETS, bullet_points=("開催", "場所", "持ち物")
    )
    model = ScriptedModel(["開催します 持ち物"])
    result = generate_candidates(model, prompt, 1)
    refl = result.candidates[0].bullet_reflections
    assert refl is not None
    assert [(r.index, r.status) for r in refl] == [
        (1, ReflectionStatus.REFLECTED),
        (2, ReflectionStatus.NOT_REFLECTED),
        (3, ReflectionStatus.REFLECTED),
    ]
    model = ScriptedModel(["x"])
    result = generate_candidates(model, prompt, 1, reflection_judge=lambda b, p: p == "場所")
    refl = result.candidates[0].bullet_reflections
    assert refl is not None
    assert [r.status is ReflectionStatus.REFLECTED for r in refl] == [False, True, False]
    assert default_reflection_judge("abc", " b ")


def test_consistency_warnings_only_with_event_info_and_candidate_kept() -> None:
    event = EventInfo(start_at=datetime(2025, 5, 1, 10, 0, tzinfo=UTC))
    with_event = generate_candidates(
        ScriptedModel(["5月2日に開催"]), make_prompt(event_info=event), 1
    )
    (cand,) = with_event.candidates
    kinds = {w.consistency.kind for w in cand.warnings if w.consistency}
    assert ConsistencyKind.MISMATCH in kinds
    assert all(w.kind is WarningKind.CONSISTENCY for w in cand.warnings)
    without = generate_candidates(ScriptedModel(["5月2日に開催"]), make_prompt(), 1)
    assert without.candidates[0].warnings == ()


@pytest.mark.parametrize("mode", [GenerationMode.PROOFREAD])
def test_rejects_proofread_mode(mode: GenerationMode) -> None:
    with pytest.raises(ValueError):
        generate_candidates(ScriptedModel(), make_prompt(generation_mode=mode), 1)


@pytest.mark.parametrize("n", [0, 6])
def test_rejects_out_of_range_n(n: int) -> None:
    with pytest.raises(ValueError):
        generate_candidates(ScriptedModel(), make_prompt(), n)


_JST = timezone(timedelta(hours=9))
_SAT_EVENT = EventInfo(
    event_name="懇親会",
    start_at=datetime(2027, 1, 9, 19, 0, tzinfo=_JST),
    end_at=datetime(2027, 1, 9, 21, 0, tzinfo=_JST),
)
_WIDE = PlatformProfile(
    max_length=200, count_method="code_points", max_hashtags=2, url_count_method="actual"
)


def test_weekday_mismatch_is_regenerated_with_correction_note() -> None:
    model = ScriptedModel(["1月9日(火)に開催"], ["1月9日(土)に開催"])
    prompt = make_prompt(event_info=_SAT_EVENT, platform_profile=_WIDE)
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert [c.body for c in result.candidates] == ["1月9日(土)に開催"]
    assert result.candidates[0].warnings == ()
    assert len(model.calls) == 2
    assert model.calls[0][0].correction_notes == ()
    assert model.calls[1][0].correction_notes != ()
    # 誤った案は既出の案として渡し、同じ案を繰り返させない
    assert "1月9日(火)に開催" in model.calls[1][0].previous_bodies


def test_weekday_mismatch_kept_with_warning_when_retries_do_not_fix_it() -> None:
    model = ScriptedModel(["1月9日(火)に開催"], ["1月9日(火)に開催!"], ["1月9日(月)に開催"])
    prompt = make_prompt(event_info=_SAT_EVENT, platform_profile=_WIDE)
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert len(model.calls) == 3
    assert len(result.candidates) == 1
    kinds = [w.consistency.kind for w in result.candidates[0].warnings if w.consistency]
    assert ConsistencyKind.MISMATCH in kinds
    assert result.warnings == ()


def test_url_mismatch_does_not_trigger_regeneration() -> None:
    event = EventInfo(event_name="会", url="https://example.com/a")
    model = ScriptedModel(["詳細 https://example.com/b https://example.com/a"])
    prompt = make_prompt(event_info=event, platform_profile=_WIDE)
    generate_candidates(model, prompt, 1, new_id=counter())
    assert len(model.calls) == 1


def test_english_weekday_mismatch_is_regenerated() -> None:
    event = EventInfo(event_name="Party", start_at=datetime(2027, 1, 9, 19, 0, tzinfo=_JST))
    model = ScriptedModel(["Join 2027-01-09 (Tue) 19:00"], ["Join 2027-01-09 (Sat) 19:00"])
    prompt = make_prompt(event_info=event, platform_profile=_WIDE)
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert [c.body for c in result.candidates] == ["Join 2027-01-09 (Sat) 19:00"]
    assert len(model.calls) == 2


def _only_warning(body: str, event: EventInfo) -> str:
    result = generate_candidates(
        ScriptedModel([body]), make_prompt(event_info=event, platform_profile=_WIDE), 1
    )
    (warning,) = [
        w
        for w in result.candidates[0].warnings
        if w.consistency and w.consistency.kind is ConsistencyKind.MISMATCH
    ]
    return warning.message


def test_mismatch_message_names_text_field_and_value_with_weekday() -> None:
    event = EventInfo(event_name="懇親会", start_at=datetime(2027, 1, 9, 19, 0, tzinfo=_JST))
    message = _only_warning("1月9日(火)に開催", event)
    assert (
        message
        == "本文の日付「1月9日(火)」が開始日時（2027-01-09 (土) 19:00 (+09:00)）と一致しません"
    )


def test_mismatch_message_lists_every_value_when_there_are_several() -> None:
    message = _only_warning("1月9日(火)に開催", _SAT_EVENT)
    assert "開始日時（2027-01-09 (土) 19:00 (+09:00)）" in message
    assert "終了日時（2027-01-09 (土) 21:00 (+09:00)）" in message
    assert message.endswith("のどれとも一致しません")


def test_missing_messages_show_the_expected_value() -> None:
    event = EventInfo(
        event_name="会",
        start_at=datetime(2027, 1, 9, 19, 0, tzinfo=_JST),
        url="https://example.com/e",
    )
    result = generate_candidates(
        ScriptedModel(["詳細はこちら"]), make_prompt(event_info=event, platform_profile=_WIDE), 1
    )
    messages = [w.message for w in result.candidates[0].warnings]
    assert messages == [
        "開始日時（2027-01-09 (土) 19:00 (+09:00)）の日付も時刻も本文に記載されていません",
        "URL（https://example.com/e）が本文に記載されていません",
    ]


def test_content_instruction_dates_do_not_trigger_mismatch_or_regeneration() -> None:
    event = EventInfo(event_name="会", start_at=datetime(2027, 1, 9, 19, 0, tzinfo=_JST))
    model = ScriptedModel(["1月9日(土) 開催。申込は 12月20日 まで"])
    prompt = make_prompt(
        event_info=event,
        platform_profile=_WIDE,
        content_instruction="申込締切は 12月20日 です",
    )
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert len(model.calls) == 1
    assert [
        w for w in result.candidates[0].warnings if w.consistency and w.consistency.matched_text
    ] == []


def _tag_prompt(**kw: object) -> Prompt:
    return make_prompt(**{"platform_profile": _WIDE, **kw})


def test_apply_fixed_hashtags_without_fixed_tags_keeps_body() -> None:
    assert apply_fixed_hashtags("本文 #a", _tag_prompt()) == "本文 #a"


def test_apply_fixed_hashtags_removes_other_tags_and_appends_missing() -> None:
    prompt = _tag_prompt(fixed_hashtags=("#Buri", "#懇親会"))
    body = apply_fixed_hashtags("#富山 で開催です #buri\n#宣伝  よろしく", prompt)
    assert extract_hashtags(body) == ("#buri", "#懇親会")
    assert "#富山" not in body and "#宣伝" not in body
    assert "  " not in body
    assert body.endswith("#懇親会")


def test_apply_fixed_hashtags_joins_trailing_tag_line() -> None:
    prompt = _tag_prompt(fixed_hashtags=("#a", "#b"))
    assert apply_fixed_hashtags("本文\n#a", prompt) == "本文\n#a #b"
    assert apply_fixed_hashtags("本文 #a #b", prompt) == "本文 #a #b"


def test_apply_fixed_hashtags_keeps_other_tags_when_additional_allowed() -> None:
    prompt = _tag_prompt(fixed_hashtags=("#a",), allow_additional_hashtags=True)
    assert apply_fixed_hashtags("本文 #x", prompt) == "本文 #x\n#a"


def test_hashtag_limit_counts_fixed_tags() -> None:
    assert hashtag_limit_for(_tag_prompt()) == 2  # min(style 5, platform 2)
    fixed = _tag_prompt(fixed_hashtags=("#a",))
    assert hashtag_limit_for(fixed) == 1
    assert hashtag_limit_for(replace(fixed, allow_additional_hashtags=True)) == 2


def test_generate_candidates_adds_fixed_tags_and_checks_length_with_them() -> None:
    prompt = _tag_prompt(fixed_hashtags=("#BuriKaigi",), platform_profile=PROFILE)
    # PROFILE の上限は 20 文字。固定タグ（10 文字）を足すと超える本文は除かれる
    model = ScriptedModel(["あいうえおかきくけこさ", "短い本文 #余計"])
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert [c.body for c in result.candidates] == ["短い本文\n#BuriKaigi"]
    assert result.candidates[0].hashtags == ("#BuriKaigi",)


def test_apply_fixed_hashtags_keeps_url_fragments() -> None:
    prompt = _tag_prompt(fixed_hashtags=("#a",))
    body = apply_fixed_hashtags("詳細 https://example.com/?q=#details #x", prompt)
    assert body == "詳細 https://example.com/?q=#details\n#a"
    assert extract_hashtags("https://example.com/?q=#details #a") == ("#a",)


def test_apply_fixed_hashtags_returns_only_tags_when_nothing_else_is_left() -> None:
    assert apply_fixed_hashtags("#unwanted", _tag_prompt(fixed_hashtags=("#a", "#b"))) == "#a #b"


def test_project_related_urls_are_not_url_mismatches() -> None:
    from message_api.domain.models import ProjectContext, RelatedUrl

    event = EventInfo(event_name="会", url="https://example.com/e")
    project = ProjectContext(related_urls=(RelatedUrl("公式", "https://example.com/"),))
    model = ScriptedModel(["詳細 https://example.com/e 公式 https://example.com/"])
    prompt = make_prompt(event_info=event, platform_profile=_WIDE, project_context=project)
    result = generate_candidates(model, prompt, 1, new_id=counter())
    assert result.candidates[0].warnings == ()
    other = ScriptedModel(["詳細 https://example.com/e https://other.example/"])
    result = generate_candidates(other, prompt, 1, new_id=counter())
    assert [w.consistency.matched_text for w in result.candidates[0].warnings if w.consistency] == [
        "https://other.example/"
    ]


@pytest.mark.parametrize(
    ("body", "bullet", "expected"),
    [
        ("開催は５月１０日です", "開催は5月10日", True),
        ("Python 勉強会", "python勉強会", True),
        ("場所：渋谷、駅から徒歩5分", "場所: 渋谷 駅から徒歩5分", True),
        ("参加は無料です", "持ち物は筆記用具", False),
        ("、。", "、。", True),  # 記号だけの項目は元の文字列が含まれていれば反映
        ("本文", "！！", False),
    ],
)
def test_default_reflection_judge_ignores_notation_differences(
    body: str, bullet: str, expected: bool
) -> None:
    assert default_reflection_judge(body, bullet) is expected


class _HintedModel:
    """盛り込み済みの要点の番号つきで本文を返す偽のモデル。"""

    def __init__(self, bodies: list[str], reflected: list[tuple[int, ...] | None]) -> None:
        self.bodies, self.reflected = bodies, reflected

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        return ModelOutput(
            candidates=tuple(self.bodies),
            model_id="fake",
            input_tokens=1,
            output_tokens=1,
            reflected_bullets=tuple(self.reflected),
        )


def test_bullets_the_model_says_it_covered_are_reflected_even_when_paraphrased() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.FROM_BULLETS,
        bullet_points=("開催は来週の土曜日", "参加費は無料", "持ち物は筆記用具"),
    )
    model = _HintedModel(["来週土曜に開催。タダで参加できます", "別の案"], [(1, 2), None])
    result = generate_candidates(model, prompt, 2, new_id=counter())
    first, second = result.candidates
    assert first.bullet_reflections is not None and second.bullet_reflections is not None
    assert [r.status for r in first.bullet_reflections] == [
        ReflectionStatus.REFLECTED,
        ReflectionStatus.REFLECTED,
        ReflectionStatus.NOT_REFLECTED,
    ]
    # モデルが答えていない案は、文字列の一致だけで判定する
    assert {r.status for r in second.bullet_reflections} == {ReflectionStatus.NOT_REFLECTED}


def test_reflection_hint_follows_the_body_after_fixed_hashtags_are_applied() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.FROM_BULLETS,
        bullet_points=("要点A",),
        platform_profile=_WIDE,
        fixed_hashtags=("#a",),
    )
    model = _HintedModel(["言い換えた文"], [(1,)])
    (candidate,) = generate_candidates(model, prompt, 1, new_id=counter()).candidates
    assert candidate.body == "言い換えた文\n#a"
    assert candidate.bullet_reflections is not None
    assert candidate.bullet_reflections[0].status is ReflectionStatus.REFLECTED


def test_duplicate_body_uses_the_first_candidates_reflection_answer() -> None:
    prompt = make_prompt(
        generation_mode=GenerationMode.FROM_BULLETS, bullet_points=("言い換えた要点",)
    )
    model = _HintedModel(["同じ本文", "同じ本文"], [None, (1,)])
    (candidate,) = generate_candidates(model, prompt, 1, new_id=counter()).candidates
    assert candidate.bullet_reflections is not None
    assert candidate.bullet_reflections[0].status is ReflectionStatus.NOT_REFLECTED
