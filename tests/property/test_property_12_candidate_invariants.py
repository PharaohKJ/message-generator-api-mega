"""Property 12: 後処理の不変条件 — 返す Candidate は制約を満たす。

**Validates: Requirements 3.8, 4.3, 6.12, 7.5, 7.8, 11.3**

偽の GenerationModel が、上限を超える本文、ハッシュタグが多すぎる本文、既出と同じ本文、
Job 内で重複する本文を混ぜて返しても、generate_candidates が返すすべての Candidate は
文字数・ハッシュタグ数・重複なしの不変条件を満たす。満たせない場合は ApiError になり、
不変条件を破る Candidate は返さない。
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from message_api.app.generation import extract_hashtags, generate_candidates
from message_api.app.model_ports import ModelOutput, Prompt
from message_api.domain.counting import count_text_length
from message_api.domain.enums import ErrorCode, GenerationMode
from message_api.domain.errors import ApiError
from message_api.domain.models import InfoItem, PlatformProfile, StyleParameters
from tests.unit.prompt_support import NOW, make_context

MAX_LENGTH = 20

# 重複が起きやすいように、短い本文は小さな語彙から選ぶ
_short_body = st.sampled_from(
    ["案A", "案B", "案C", "案D", " 案A ", "案B\n", "\t案C", "案E #x", "案F #Y #z", "項目1 案"]
)
_too_long_body = st.integers(MAX_LENGTH + 1, MAX_LENGTH + 10).map(lambda k: "あ" * k)
_too_many_tags_body = st.just("#a #b #c #d")
_body = st.one_of(_short_body, _short_body, _too_long_body, _too_many_tags_body)
_round = st.lists(_body, min_size=0, max_size=8)
_rounds = st.lists(_round, min_size=1, max_size=4)
_previous = st.lists(_short_body, max_size=4)


class RoundsModel:
    """呼び出しごとに用意した本文の一覧を返す偽のモデル。使い切ったら空を返す。"""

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


def _build_prompt(
    mode: GenerationMode,
    profile: PlatformProfile,
    style: StyleParameters,
    bullets: tuple[str, ...] | None,
    url_basis: str | None,
) -> Prompt:
    return Prompt(
        generation_mode=mode,
        platform_id="x",
        platform_profile=profile,
        style_parameters=style,
        template_version="v1",
        context=make_context(
            project_info=[] if url_basis is None else [InfoItem("URL", url_basis, NOW, NOW)]
        ),
        instruction="告知する",
        bullet_points=bullets,
    )


@given(
    mode=st.sampled_from([GenerationMode.GENERATE, GenerationMode.FROM_BULLETS]),
    n=st.integers(1, 5),
    rounds=_rounds,
    previous=_previous,
    max_hashtags=st.integers(0, 3),
    hashtag_count=st.integers(0, 5),
    bullet_count=st.integers(1, 4),
    with_event=st.booleans(),
)
def test_returned_candidates_satisfy_invariants(
    mode: GenerationMode,
    n: int,
    rounds: list[list[str]],
    previous: list[str],
    max_hashtags: int,
    hashtag_count: int,
    bullet_count: int,
    with_event: bool,
) -> None:
    """Property 12: 後処理の不変条件 — 返す Candidate は制約を満たす。

    **Validates: Requirements 3.8, 4.3, 6.12, 7.5, 7.8, 11.3**

    文字数・ハッシュタグ数・重複なし・反映状況・Candidate_ID の一意性を、
    返した全件について確かめる。
    根拠の値があっても Candidate は除かれない（要件 12.7）。
    """
    bullets = (
        tuple(f"項目{i}" for i in range(1, bullet_count + 1))
        if mode is GenerationMode.FROM_BULLETS
        else None
    )
    profile = _profile(max_hashtags)
    basis = "https://example.com/e" if with_event else None
    prompt = _build_prompt(mode, profile, _style(hashtag_count), bullets, basis)
    try:
        result = generate_candidates(RoundsModel(rounds), prompt, n, previous_bodies=previous)
    except ApiError as exc:
        # 満たせないときは Candidate を返さず、エラーにする
        assert exc.error.error_code in (ErrorCode.LENGTH_LIMIT_UNMET, ErrorCode.NO_NEW_CANDIDATE)
        return

    candidates = result.candidates
    assert 1 <= len(candidates) <= n
    tag_limit = min(hashtag_count, max_hashtags)
    prior_keys = {p.strip() for p in previous}

    # (e) Candidate_ID が一意
    ids = [c.candidate_id for c in candidates]
    assert len(set(ids)) == len(ids)

    # (c) Job 内の他の案とも既出の案とも、前後の空白を除いて異なる
    keys = [c.body.strip() for c in candidates]
    assert len(set(keys)) == len(keys)
    assert not (set(keys) & prior_keys)

    for c in candidates:
        # (a) 文字数が上限以下で、length が数えた値と一致する
        counted = count_text_length(c.body, profile)
        assert counted <= profile.max_length
        assert c.length == counted
        # (b) ハッシュタグ数が上限以下で、一覧は本文に現れる順の表記のまま
        tags = extract_hashtags(c.body)
        assert len(tags) <= tag_limit
        assert tuple(c.hashtags) == tags
        # (d) from_bullets では反映状況が項目と同じ件数・同じ順で、番号は 1 始まりの連番
        if mode is GenerationMode.FROM_BULLETS:
            assert c.bullet_reflections is not None
            assert [r.index for r in c.bullet_reflections] == list(range(1, bullet_count + 1))
        else:
            assert c.bullet_reflections is None
