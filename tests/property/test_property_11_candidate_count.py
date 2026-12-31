"""Property 11: 返した Candidate と警告で示した件数の合計は指定した候補数に等しい。

**Validates: Requirements 3.5, 3.7, 5.1, 11.5**

偽の GenerationModel が、規定より少ない・多い本文、上限を超える本文、既出と同じ本文、
互いに重複する本文、ハッシュタグが多すぎる本文を混ぜて返しても、generate と from_bullets では
「Candidate の件数 + 警告の不足件数 = n」が成り立つ。Candidate が 0 件なら ApiError になる。
proofread は候補数やモデルの返す本文の数によらず Candidate が常に 1 件になる。
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from message_api.app.generation import generate_candidates
from message_api.app.model_ports import ModelOutput, Prompt
from message_api.app.proofreading import proofread_message
from message_api.domain.enums import ErrorCode, GenerationMode, ProofreadLevel, WarningKind
from message_api.domain.errors import ApiError
from message_api.domain.models import PlatformProfile, StyleParameters
from tests.unit.prompt_support import make_context

MAX_LENGTH = 20

# 重複が起きやすいように、短い本文は小さな語彙から選ぶ
_short_body = st.sampled_from(["案A", "案B", "案C", "案D", " 案A ", "案B\n", "\t案C", "案E #x"])
_too_long_body = st.integers(MAX_LENGTH + 1, MAX_LENGTH + 10).map(lambda k: "あ" * k)
_too_many_tags_body = st.just("#a #b #c #d")
_body = st.one_of(_short_body, _short_body, _too_long_body, _too_many_tags_body)
# 1 回の呼び出しで返す本文の一覧。n より少ない場合も多い場合も、空の場合もある
_round = st.lists(_body, min_size=0, max_size=8)
_rounds = st.lists(_round, min_size=1, max_size=4)
_previous = st.lists(_short_body, max_size=4)


class RoundsModel:
    """呼び出しごとに用意した本文の一覧を返す偽のモデル。用意した分を使い切ったら空を返す。"""

    def __init__(self, rounds: list[list[str]]) -> None:
        self.rounds = list(rounds)

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        bodies = self.rounds.pop(0) if self.rounds else []
        return ModelOutput(
            candidates=tuple(bodies), model_id="fake", input_tokens=1, output_tokens=1
        )


def _profile(max_hashtags: int) -> PlatformProfile:
    return PlatformProfile(
        max_length=MAX_LENGTH,
        count_method="code_points",
        max_hashtags=max_hashtags,
        url_count_method="actual",
    )


def _style(hashtag_count: int) -> StyleParameters:
    return StyleParameters(
        tone="friendly",
        writing_style="polite",
        length="short",
        emoji_amount="none",
        hashtag_count=hashtag_count,
        output_language="ja",
    )


def _prompt(mode: GenerationMode, max_hashtags: int, hashtag_count: int, **kw: object) -> Prompt:
    base: dict[str, object] = {
        "generation_mode": mode,
        "platform_id": "x",
        "platform_profile": _profile(max_hashtags),
        "style_parameters": _style(hashtag_count),
        "template_version": "v1",
        "context": make_context(),
        "instruction": "告知する",
    }
    base.update(kw)
    return Prompt(**base)  # type: ignore[arg-type]


def _shortfall_total(warnings: tuple) -> int:  # type: ignore[type-arg]
    """結果の警告に示された「不足した件数」の合計（文字数・ハッシュタグ上限と重複の分）。"""
    return sum(
        int(w.details["shortfall"])
        for w in warnings
        if w.kind in (WarningKind.LENGTH_SHORTFALL, WarningKind.DUPLICATE_SHORTFALL)
    )


@given(
    mode=st.sampled_from([GenerationMode.GENERATE, GenerationMode.FROM_BULLETS]),
    n=st.integers(1, 5),
    rounds=_rounds,
    previous=_previous,
    max_hashtags=st.integers(0, 3),
    hashtag_count=st.integers(0, 5),
)
def test_candidates_plus_shortfall_equals_n(
    mode: GenerationMode,
    n: int,
    rounds: list[list[str]],
    previous: list[str],
    max_hashtags: int,
    hashtag_count: int,
) -> None:
    """Property 11: 返した Candidate と警告で示した件数の合計は指定した候補数に等しい。

    **Validates: Requirements 3.5, 3.7, 11.5**

    成功したときは、件数が 1 以上 n 以下で、Candidate の件数と警告の不足件数の和が n に等しく、
    本文は前後の空白を除いて互いに異なる。0 件のときは 422・retryable=false の ApiError になる。
    """
    bullets = ("項目1", "項目2") if mode is GenerationMode.FROM_BULLETS else None
    prompt = _prompt(mode, max_hashtags, hashtag_count, bullet_points=bullets)
    try:
        result = generate_candidates(RoundsModel(rounds), prompt, n, previous_bodies=previous)
    except ApiError as exc:
        # 0 件で成功することはない（要件 7.10、11.6）
        assert exc.error.error_code in (ErrorCode.LENGTH_LIMIT_UNMET, ErrorCode.NO_NEW_CANDIDATE)
        assert exc.http_status == 422
        assert exc.error.retryable is False
        return

    count = len(result.candidates)
    assert 1 <= count <= n
    assert count + _shortfall_total(result.warnings) == n
    if count == n:
        assert result.warnings == ()
    stripped = [c.body.strip() for c in result.candidates]
    assert len(set(stripped)) == len(stripped)


@given(
    n=st.integers(1, 5),
    returned=st.lists(_body, min_size=0, max_size=8),
    level=st.sampled_from([None, *ProofreadLevel]),
)
def test_proofread_always_returns_single_candidate(
    n: int, returned: list[str], level: ProofreadLevel | None
) -> None:
    """Property 11: proofread は候補数やモデルの返す本文の数によらず Candidate が 1 件になる。

    **Validates: Requirements 5.1**
    """
    prompt = _prompt(
        GenerationMode.PROOFREAD,
        3,
        3,
        draft_message="下書きです",
        proofread_level=level,
        candidate_count=n,
    )
    model = RoundsModel([returned])
    result = proofread_message(model, prompt)
    # Candidate は 1 件の値で返る。複数件を返す経路がないことを、本文が 1 つであることで確かめる
    assert isinstance(result.candidate.body, str)
    assert result.candidate.body == "下書きです"
    assert result.candidate.changes == ()
