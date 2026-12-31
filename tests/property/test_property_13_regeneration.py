"""Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

**Validates: Requirements 10.1, 10.3, 10.9, 20.8**
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st

from message_api.api.validation import ReferenceInput, RegenerationRequest, StyleOverrides
from message_api.app.regeneration import build_regeneration_input
from message_api.domain.enums import (
    ErrorCode,
    GenerationMode,
    JobStatus,
    ProofreadLevel,
    ReferenceMethod,
)
from message_api.domain.errors import ApiError
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    ReferenceMessage,
    StyleParameters,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)

_text = st.text(min_size=1, max_size=20)
_opt_text = st.one_of(st.none(), _text)

_style = st.builds(
    StyleParameters,
    tone=_text,
    writing_style=_text,
    length=_text,
    emoji_amount=_text,
    hashtag_count=st.integers(min_value=0, max_value=10),
    output_language=_text,
)

_event_id = st.one_of(st.none(), _text)

_reference = st.builds(
    ReferenceMessage,
    method=st.sampled_from([ReferenceMethod.DIRECT, ReferenceMethod.CANDIDATE_ID]),
    body=_text,
    candidate_id=_opt_text,
)

_candidate = st.builds(
    Candidate,
    candidate_id=_text,
    body=_text,
    hashtags=st.just(()),
    length=st.integers(min_value=1, max_value=300),
)

_candidates = st.lists(_candidate, min_size=1, max_size=5, unique_by=lambda c: c.candidate_id)

_instruction = st.one_of(st.none(), _text)


@st.composite
def _ancestors(draw: st.DrawFn) -> tuple[GenerationJob, ...]:
    """親に近い順の祖先の系列を作る。祖先は追加指示だけを持てばよい。"""
    instructions = draw(st.lists(_instruction, max_size=4))
    return tuple(
        _job(job_id=f"anc-{i}", input=JobInput(additional_instruction=text))
        for i, text in enumerate(instructions)
    )


def _job(**changes: object) -> GenerationJob:
    base = GenerationJob(
        job_id="parent",
        api_client_id="client",
        owner_id="owner",
        project_id="prj_1",
        status=JobStatus.SUCCEEDED,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(),
        style_parameters=StyleParameters("a", "b", "c", "d", 1, "ja"),
        created_at=T0,
        updated_at=T0,
    )
    return replace(base, **changes)


@st.composite
def _parent(draw: st.DrawFn) -> GenerationJob:
    """succeeded の親 Generation_Job を作る。"""
    mode = draw(st.sampled_from(list(GenerationMode)))
    job_input = JobInput(
        instruction=draw(_opt_text),
        event_id=draw(_event_id),
        max_length=draw(st.one_of(st.none(), st.integers(min_value=1, max_value=100))),
        hashtag_count_explicit=draw(st.booleans()),
        bullet_points=draw(
            st.one_of(st.none(), st.lists(_text, max_size=4).map(tuple)),
        ),
        draft_message=draw(_opt_text),
        style_preset_id=draw(_opt_text),
        additional_instruction=draw(_instruction),
        candidate_count=draw(st.one_of(st.none(), st.integers(min_value=1, max_value=5))),
    )
    return _job(
        job_id="parent",
        owner_id=draw(_text),
        generation_mode=mode,
        platform=draw(_text),
        input=job_input,
        style_parameters=draw(_style),
        proofread_level=draw(st.one_of(st.none(), st.sampled_from(list(ProofreadLevel)))),
        reference_messages=tuple(draw(st.lists(_reference, max_size=3))),
    )


_overrides = st.builds(
    StyleOverrides,
    tone=_opt_text,
    writing_style=_opt_text,
    length=_opt_text,
    emoji_amount=_opt_text,
    hashtag_count=st.one_of(st.none(), st.integers(min_value=0, max_value=10)),
    output_language=_opt_text,
)

# リクエストの Reference_Message。None は未指定、空のタプルは「なし」への置き換え
_reference_inputs = st.one_of(
    st.none(),
    st.lists(
        st.one_of(
            st.builds(ReferenceInput, body=_text),
            st.builds(ReferenceInput, candidate_id=_text),
        ),
        max_size=3,
    ).map(tuple),
)


def _resolve(item: ReferenceInput) -> ReferenceMessage:
    """テスト用の解決関数。入力から決まる値を返す。"""
    if item.candidate_id is not None:
        return ReferenceMessage(
            ReferenceMethod.CANDIDATE_ID, f"本文:{item.candidate_id}", item.candidate_id
        )
    return ReferenceMessage(ReferenceMethod.DIRECT, item.body or "")


@st.composite
def _request(draw: st.DrawFn) -> RegenerationRequest:
    return RegenerationRequest(
        instruction=draw(st.one_of(st.none(), _text)),
        style_preset_id=draw(_opt_text),
        style_overrides=draw(_overrides),
        candidate_count=draw(st.one_of(st.none(), st.integers(min_value=1, max_value=5))),
        reference_messages=draw(_reference_inputs),
    )


@st.composite
def _scenario(draw: st.DrawFn):
    parent = draw(_parent())
    request = draw(_request())
    return parent, request, draw(_candidates), draw(_ancestors())


def _build(parent, request, candidates, ancestors=()):
    return build_regeneration_input(
        parent,
        request,
        parent_candidates=candidates,
        ancestors=ancestors,
        resolve_reference=_resolve,
    )


@given(_scenario())
def test_inherits_unspecified_items_and_appends_instruction(scenario) -> None:
    """Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

    **Validates: Requirements 10.1, 20.8**
    """
    parent, request, candidates, ancestors = scenario
    plan = _build(parent, request, candidates, ancestors)

    assert plan.parent_job_id == parent.job_id
    assert plan.generation_mode == parent.generation_mode
    assert plan.platform == parent.platform
    assert plan.event_id == parent.input.event_id
    assert plan.instruction == parent.input.instruction
    assert plan.max_length == parent.input.max_length
    assert plan.bullet_points == parent.input.bullet_points
    assert plan.draft_message == parent.input.draft_message
    assert plan.proofread_level == parent.proofread_level

    # 追加指示は、祖先の指示（古い順）、親の指示、今回の指示の順
    chain = [*reversed(ancestors), parent]
    expected = [j.input.additional_instruction for j in chain if j.input.additional_instruction]
    appended = (request.instruction,) if request.instruction else ()
    assert plan.additional_instructions == (*expected, *appended)


@given(_scenario())
def test_overrides_specified_items_only(scenario) -> None:
    """Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

    **Validates: Requirements 10.3**
    """
    parent, request, candidates, ancestors = scenario
    plan = _build(parent, request, candidates, ancestors)

    # Style_Preset は指定があれば置き換え、なければ親のもの。個別の指定か Preset があれば、
    # ハッシュタグ数は明示されたものとして扱う（スタイルの解決は呼び出し側）
    assert plan.style_preset_id == (request.style_preset_id or parent.input.style_preset_id)
    explicit = (
        parent.input.hashtag_count_explicit
        or request.style_overrides.hashtag_count is not None
        or request.style_preset_id is not None
    )
    assert plan.hashtag_count_explicit is explicit
    # 候補数
    expected_count = (
        request.candidate_count
        if request.candidate_count is not None
        else parent.input.candidate_count
    )
    assert plan.candidate_count == expected_count

    # Reference_Message は未指定なら親の一覧、指定（空を含む）なら全体を置き換える
    if request.reference_messages is None:
        assert plan.reference_messages == parent.reference_messages
    else:
        assert plan.reference_messages == tuple(_resolve(i) for i in request.reference_messages)


@given(_scenario())
def test_does_not_change_originals_and_is_deterministic(scenario) -> None:
    """Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

    **Validates: Requirements 10.9**
    """
    parent, request, candidates, ancestors = scenario
    before_parent = parent.to_dict()
    before_candidates = [c.to_dict() for c in candidates]
    before_request = replace(request)

    first = _build(parent, request, candidates, ancestors)
    second = _build(parent, request, candidates, ancestors)

    assert first == second
    assert parent.to_dict() == before_parent
    assert [c.to_dict() for c in candidates] == before_candidates
    assert request == before_request


@given(_scenario(), st.data())
def test_rewrite_target_and_candidate_id_check(scenario, data) -> None:
    """Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

    **Validates: Requirements 10.1, 10.9**
    """
    parent, request, candidates, ancestors = scenario

    # 親の Candidate_ID を指定すると、書き直す対象の本文がその Candidate の本文になる
    target = data.draw(st.sampled_from(candidates))
    plan = _build(parent, replace(request, candidate_id=target.candidate_id), candidates, ancestors)
    assert plan.target_candidate_id == target.candidate_id
    assert plan.rewrite_target_body == target.body

    # 親の Candidate でない Candidate_ID は 400
    unknown = "unknown-" + "".join(c.candidate_id for c in candidates)
    with pytest.raises(ApiError) as exc:
        _build(parent, replace(request, candidate_id=unknown), candidates, ancestors)
    assert exc.value.error.error_code is ErrorCode.CANDIDATE_NOT_IN_PARENT_JOB
    assert exc.value.http_status == 400


@given(
    _scenario(),
    st.sampled_from([JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.FAILED]),
)
def test_parent_not_succeeded_is_409(scenario, status) -> None:
    """Property 13: 再生成は元の入力を引き継ぎ、指定で上書きし、元の結果を変えない

    **Validates: Requirements 10.1, 10.9**
    """
    parent, request, candidates, ancestors = scenario
    with pytest.raises(ApiError) as exc:
        _build(replace(parent, status=status), request, candidates, ancestors)
    assert exc.value.error.error_code is ErrorCode.PARENT_JOB_NOT_SUCCEEDED
    assert exc.value.http_status == 409
    assert exc.value.error.retryable is (status is not JobStatus.FAILED)
