"""再生成の入力の組み立て（app/regeneration）の単体テスト。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from message_api.api.validation import ReferenceInput, RegenerationRequest, StyleOverrides
from message_api.app.regeneration import (
    build_regeneration_input,
    collect_ancestor_job_ids,
    collect_ancestors,
)
from message_api.domain.enums import (
    DeliveryMode,
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    ProofreadLevel,
    ReferenceMethod,
)
from message_api.domain.errors import ApiError
from message_api.domain.models import (
    Candidate,
    EventInfo,
    GenerationJob,
    JobInput,
    ReferenceMessage,
    StyleParameters,
)

T0 = datetime(2025, 1, 1, tzinfo=UTC)
STYLE = StyleParameters("friendly", "polite", "medium", "few", 2, "ja")
REF = ReferenceMessage(ReferenceMethod.DIRECT, "参考の文面")
CANDIDATES = (
    Candidate("c1", "本文1", (), 3),
    Candidate("c2", "本文2", (), 3),
)


def _job(**changes: object) -> GenerationJob:
    base = GenerationJob(
        job_id="job-1",
        api_client_id="client-1",
        owner_id="owner-1",
        status=JobStatus.SUCCEEDED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.FROM_BULLETS,
        platform="x",
        input=JobInput(
            event_info=EventInfo(event_name="勉強会", venue="東京"),
            bullet_points=("a", "b"),
            draft_message="下書き",
            style_preset_id="casual",
            style_instruction="明るく",
            candidate_count=4,
        ),
        style_parameters=STYLE,
        created_at=T0,
        updated_at=T0,
        proofread_level=ProofreadLevel.STANDARD,
        reference_messages=(REF,),
    )
    return replace(base, **changes)


def _request(**changes: object) -> RegenerationRequest:
    base = RegenerationRequest(
        owner_id="owner-1",
        idempotency_key="k",
        additional_instruction="もっと短く",
        delivery_mode=DeliveryMode.SYNC,
    )
    return replace(base, **changes)


def _build(parent: GenerationJob, request: RegenerationRequest, **kwargs: object):
    return build_regeneration_input(parent, request, parent_candidates=CANDIDATES, **kwargs)  # type: ignore[arg-type]


def test_inherits_all_items() -> None:
    parent = _job()
    plan = _build(parent, _request())
    assert plan.parent_job_id == "job-1"
    assert plan.message_type is MessageType.SNS_POST
    assert plan.generation_mode is GenerationMode.FROM_BULLETS
    assert plan.platform == "x"
    assert plan.event_info == parent.input.event_info
    assert plan.bullet_points == ("a", "b")
    assert plan.draft_message == "下書き"
    assert plan.proofread_level is ProofreadLevel.STANDARD
    assert plan.style_instruction == "明るく"
    assert plan.style_preset_id == "casual"
    assert plan.candidate_count == 4
    assert plan.style_parameters == STYLE
    assert plan.reference_messages == (REF,)
    assert plan.additional_instructions == ("もっと短く",)
    assert plan.target_candidate_id is None
    assert plan.rewrite_target_body is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tone", "formal"),
        ("writing_style", "casual"),
        ("length", "long"),
        ("emoji_amount", "many"),
        ("hashtag_count", 0),
        ("output_language", "en"),
    ],
)
def test_overrides_only_specified_style_field(field: str, value: object) -> None:
    plan = _build(_job(), _request(style_overrides=StyleOverrides(**{field: value})))
    expected = replace(STYLE, **{field: value})
    assert plan.style_parameters == expected


def test_overrides_candidate_count() -> None:
    assert _build(_job(), _request(candidate_count=2)).candidate_count == 2


def test_candidate_count_none_stays_none_for_proofread_parent() -> None:
    parent = _job(
        generation_mode=GenerationMode.PROOFREAD,
        input=JobInput(draft_message="x", candidate_count=None),
    )
    assert _build(parent, _request()).candidate_count is None


def test_reference_none_inherits() -> None:
    assert _build(_job(), _request(reference_messages=None)).reference_messages == (REF,)


def test_reference_empty_replaces_with_empty() -> None:
    assert _build(_job(), _request(reference_messages=())).reference_messages == ()


def test_reference_specified_replaces_whole_list() -> None:
    new = ReferenceMessage(ReferenceMethod.CANDIDATE_ID, "別の本文", "c9")

    def resolve(item: ReferenceInput) -> ReferenceMessage:
        assert item.candidate_id == "c9"
        return new

    plan = _build(
        _job(),
        _request(reference_messages=(ReferenceInput(candidate_id="c9"),)),
        resolve_reference=resolve,
    )
    assert plan.reference_messages == (new,)


def test_reference_specified_without_resolver_raises() -> None:
    with pytest.raises(ValueError):
        _build(_job(), _request(reference_messages=(ReferenceInput(body="x"),)))


def test_parent_without_references_inherits_empty() -> None:
    assert _build(_job(reference_messages=()), _request()).reference_messages == ()


def test_additional_instructions_accumulate_oldest_first() -> None:
    grand = _job(job_id="job-0", input=JobInput(additional_instruction="最初の指示"))
    parent = _job(
        job_id="job-1",
        parent_job_id="job-0",
        input=JobInput(additional_instruction="次の指示"),
    )
    plan = _build(parent, _request(additional_instruction="今回"), ancestors=(grand,))
    assert plan.additional_instructions == ("最初の指示", "次の指示", "今回")


def test_candidate_id_sets_rewrite_target() -> None:
    plan = _build(_job(), _request(candidate_id="c2"))
    assert plan.target_candidate_id == "c2"
    assert plan.rewrite_target_body == "本文2"


def test_candidate_id_not_in_parent_is_400() -> None:
    with pytest.raises(ApiError) as exc:
        _build(_job(), _request(candidate_id="zzz"))
    assert exc.value.error.error_code is ErrorCode.CANDIDATE_NOT_IN_PARENT_JOB
    assert exc.value.http_status == 400


@pytest.mark.parametrize(
    ("status", "retryable"),
    [
        (JobStatus.QUEUED, True),
        (JobStatus.PROCESSING, True),
        (JobStatus.FAILED, False),
    ],
)
def test_parent_not_succeeded_is_409(status: JobStatus, retryable: bool) -> None:
    with pytest.raises(ApiError) as exc:
        _build(_job(status=status), _request())
    assert exc.value.error.error_code is ErrorCode.PARENT_JOB_NOT_SUCCEEDED
    assert exc.value.error.retryable is retryable
    assert exc.value.http_status == 409


def test_owner_mismatch_is_404_even_if_parent_not_succeeded() -> None:
    with pytest.raises(ApiError) as exc:
        _build(_job(status=JobStatus.FAILED), _request(owner_id="other"))
    assert exc.value.error.error_code is ErrorCode.NOT_FOUND
    assert exc.value.http_status == 404


def test_does_not_modify_inputs() -> None:
    parent = _job()
    request = _request(style_overrides=StyleOverrides(tone="formal"), candidate_id="c1")
    candidates = list(CANDIDATES)
    before = (parent.to_dict(), request, list(candidates))
    build_regeneration_input(parent, request, parent_candidates=candidates)
    assert (parent.to_dict(), request, candidates) == before


def test_collect_ancestors_nearest_first() -> None:
    jobs = {
        "a": _job(job_id="a"),
        "b": _job(job_id="b", parent_job_id="a"),
        "c": _job(job_id="c", parent_job_id="b"),
    }
    assert collect_ancestor_job_ids(jobs["c"], jobs.get) == ("b", "a")
    assert collect_ancestor_job_ids(jobs["a"], jobs.get) == ()
    assert [j.job_id for j in collect_ancestors(jobs["c"], jobs.get)] == ["b", "a"]


def test_collect_ancestors_stops_on_missing_or_cycle() -> None:
    child = _job(job_id="c", parent_job_id="gone")
    assert collect_ancestor_job_ids(child, lambda _id: None) == ()
    jobs = {
        "a": _job(job_id="a", parent_job_id="b"),
        "b": _job(job_id="b", parent_job_id="a"),
    }
    assert collect_ancestor_job_ids(jobs["a"], jobs.get) == ("b",)


def test_include_event_url_is_inherited_and_defaults_to_required() -> None:
    from message_api.domain.enums import UrlPolicy

    assert _build(_job(), _request()).include_event_url is UrlPolicy.REQUIRED
    parent = _job()
    parent = replace(parent, input=replace(parent.input, include_event_url="omit"))
    assert _build(parent, _request()).include_event_url is UrlPolicy.OMIT


def test_content_instruction_is_inherited() -> None:
    parent = _job()
    parent = replace(parent, input=replace(parent.input, content_instruction="締切の案内"))
    assert _build(parent, _request()).content_instruction == "締切の案内"


def test_hashtag_settings_are_inherited() -> None:
    parent = _job()
    parent = replace(
        parent,
        input=replace(
            parent.input,
            fixed_hashtags=("#a",),
            allow_additional_hashtags=True,
            reserved_length=30,
            hashtag_count_explicit=True,
        ),
    )
    plan = _build(parent, _request())
    assert plan.fixed_hashtags == ("#a",)
    assert (plan.allow_additional_hashtags, plan.reserved_length) == (True, 30)
    assert plan.hashtag_count_explicit is True


def test_project_context_is_inherited() -> None:
    from message_api.domain.models import ProjectContext

    project = ProjectContext(name="BuriKaigi", hashtags=("#a",))
    parent = _job()
    parent = replace(parent, input=replace(parent.input, project_context=project))
    assert _build(parent, _request()).project_context == project
