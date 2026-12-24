"""ドメインの列挙・状態遷移・値オブジェクトの単体テスト。"""

from __future__ import annotations

import itertools
import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone

import pytest

from message_api.domain.enums import (
    ChangeKind,
    ConsistencyKind,
    ConsistencyTarget,
    ConsistencyValueType,
    DeliveryMode,
    ErrorCode,
    GenerationMode,
    JobStatus,
    MessageType,
    ProofreadLevel,
    ReferenceMethod,
    ReflectionStatus,
    WarningKind,
    can_transition,
)
from message_api.domain.models import (
    BulletReflection,
    Candidate,
    Change,
    ConsistencyWarning,
    ErrorBody,
    ErrorItem,
    EventInfo,
    GenerationJob,
    JobInput,
    Platform,
    PlatformProfile,
    ReferenceMessage,
    ResultEnvelope,
    StyleParameters,
    StylePreset,
    Warning,
)

JST = timezone(timedelta(hours=9))
T0 = datetime(2025, 5, 10, 14, 0, tzinfo=JST)
T1 = datetime(2025, 5, 10, 16, 30, tzinfo=UTC)


def test_列挙の値は英語の識別子() -> None:
    assert [m.value for m in GenerationMode] == ["generate", "from_bullets", "proofread"]
    assert [s.value for s in JobStatus] == ["queued", "processing", "succeeded", "failed"]
    assert [p.value for p in ProofreadLevel] == ["minimal", "standard", "rewrite"]
    assert [k.value for k in ChangeKind] == [
        "typo",
        "grammar",
        "notation",
        "style",
        "length_adjustment",
    ]
    assert [d.value for d in DeliveryMode] == ["sync", "callback", "pubsub"]
    assert [k.value for k in ConsistencyKind] == ["mismatch", "missing"]
    assert [r.value for r in ReflectionStatus] == ["reflected", "not_reflected"]
    assert [t.value for t in MessageType] == ["sns_post"]
    assert ErrorCode.CONTENT_POLICY_VIOLATION.value == "content_policy_violation"
    assert ErrorCode.CONTENT_CHECK_UNAVAILABLE.value == "content_check_unavailable"
    assert {w.value for w in WarningKind} >= {"length_exceeded", "consistency"}


ALLOWED = {
    (JobStatus.QUEUED, JobStatus.PROCESSING),
    (JobStatus.QUEUED, JobStatus.FAILED),
    (JobStatus.PROCESSING, JobStatus.SUCCEEDED),
    (JobStatus.PROCESSING, JobStatus.FAILED),
}


@pytest.mark.parametrize(("src", "dst"), sorted(ALLOWED))
def test_許可された遷移は_true(src: JobStatus, dst: JobStatus) -> None:
    assert can_transition(src, dst) is True


@pytest.mark.parametrize(
    ("src", "dst"),
    [p for p in itertools.product(JobStatus, JobStatus) if p not in ALLOWED],
)
def test_許可されない遷移は_false(src: JobStatus, dst: JobStatus) -> None:
    assert can_transition(src, dst) is False


STYLE = StyleParameters("friendly", "polite", "medium", "few", 2, "ja")
PROFILE = PlatformProfile(280, "weighted", 2, "fixed_23")
WARNING_PLAIN = Warning(WarningKind.LENGTH_SHORTFALL, "不足", {"shortfall": 1})
CONSISTENCY = ConsistencyWarning(
    ConsistencyKind.MISMATCH,
    ConsistencyTarget.CANDIDATE,
    "start_at",
    ("2025-05-10", "14:00"),
    ConsistencyValueType.DATE,
    "5月11日",
    3,
    8,
)
CHANGE = Change("おはよう", "おはよー", 0, 4, ChangeKind.STYLE, "口調をそろえた")
CANDIDATE_BULLETS = Candidate(
    "c1",
    "本文 #a",
    ("#a",),
    5,
    (
        Warning(WarningKind.CONSISTENCY, "不一致", None, CONSISTENCY),
        WARNING_PLAIN,
    ),
    bullet_reflections=(
        BulletReflection(1, ReflectionStatus.REFLECTED),
        BulletReflection(2, ReflectionStatus.NOT_REFLECTED),
    ),
)
CANDIDATE_PROOF = Candidate("c2", "校正後", (), 3, changes=(CHANGE,))
CANDIDATE_NO_CHANGE = Candidate("c3", "同じ", (), 2, changes=())
EVENT = EventInfo(
    "ev1",
    "春祭り",
    T0,
    T1,
    "公園",
    "概要",
    "https://example.com/a",
    "どなたでも",
    "実行委員会",
    (("定員", "100"), ("料金", "無料")),
)
ERROR = ErrorBody(
    ErrorCode.INVALID_REQUEST,
    "入力が不正",
    False,
    "j1",
    (
        ErrorItem("bullet_points[0]", "空"),
        ErrorItem("platform", "未対応", ErrorCode.UNSUPPORTED_VALUE, ("x", "instagram")),
    ),
)
REF = ReferenceMessage(ReferenceMethod.CANDIDATE_ID, "手本", "c0")
REF_DIRECT = ReferenceMessage(ReferenceMethod.DIRECT, "直接")


def _job() -> GenerationJob:
    return GenerationJob(
        job_id="j1",
        api_client_id="client",
        owner_id="owner",
        status=JobStatus.FAILED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.PROOFREAD,
        platform="x",
        input=JobInput(
            event_info=EVENT,
            bullet_points=("a", "b"),
            draft_message="下書き",
            style_preset_id="default",
            style_instruction="明るく",
            additional_instruction="短く",
            candidate_count=3,
            target_candidate_id="c1",
        ),
        style_parameters=STYLE,
        created_at=T0,
        updated_at=T1,
        delivery_mode=DeliveryMode.SYNC,
        proofread_level=ProofreadLevel.STANDARD,
        reference_messages=(REF, REF_DIRECT),
        parent_job_id="j0",
        correlation_id="corr",
        model_id="model",
        template_version="v1",
        compared_candidate_ids=("c0",),
        warnings=(WARNING_PLAIN,),
        error=ERROR,
    )


def _envelope() -> ResultEnvelope:
    return ResultEnvelope(
        job_id="j1",
        parent_job_id="j0",
        status=JobStatus.SUCCEEDED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.FROM_BULLETS,
        platform="x",
        style_parameters=STYLE,
        proofread_level=None,
        reference_messages=(REF,),
        candidates=(CANDIDATE_BULLETS, CANDIDATE_PROOF, CANDIDATE_NO_CHANGE),
        warnings=(WARNING_PLAIN,),
        error=None,
        correlation_id="corr",
        created_at=T0,
        updated_at=T1,
    )


@pytest.mark.parametrize(
    "obj",
    [
        STYLE,
        StylePreset("default", "標準", "説明", STYLE, True),
        PROFILE,
        Platform("x", "X", PROFILE),
        EVENT,
        EventInfo(),
        CHANGE,
        BulletReflection(1, ReflectionStatus.REFLECTED),
        CONSISTENCY,
        ConsistencyWarning(
            ConsistencyKind.MISSING, ConsistencyTarget.DRAFT_MESSAGE, "url", ("https://e.com",)
        ),
        WARNING_PLAIN,
        Warning(WarningKind.CONSISTENCY, "m", None, CONSISTENCY),
        CANDIDATE_BULLETS,
        CANDIDATE_PROOF,
        CANDIDATE_NO_CHANGE,
        REF,
        REF_DIRECT,
        ErrorItem("f", "r"),
        ERROR,
        JobInput(),
        _job(),
        _envelope(),
    ],
    ids=lambda o: type(o).__name__,
)
def test_to_dict_from_dict_の往復で元に戻り_json_にできる(obj: object) -> None:
    data = obj.to_dict()  # type: ignore[attr-defined]
    restored = type(obj).from_dict(json.loads(json.dumps(data)))  # type: ignore[attr-defined]
    assert restored == obj


def test_日時は_iso8601_の文字列でオフセットを保つ() -> None:
    data = _envelope().to_dict()
    assert data["created_at"] == "2025-05-10T14:00:00+09:00"
    assert EventInfo.from_dict(EVENT.to_dict()).start_at == T0
    assert EventInfo.from_dict({"start_at": "2025-05-10T05:00:00Z"}).start_at == datetime(
        2025, 5, 10, 5, tzinfo=UTC
    )


def test_タイムゾーンなしの日時は拒否する() -> None:
    naive = datetime(2025, 5, 10, 14, 0)
    with pytest.raises(ValueError):
        EventInfo(start_at=naive).to_dict()
    with pytest.raises(ValueError):
        EventInfo.from_dict({"start_at": "2025-05-10T14:00:00"})


def test_result_envelope_の_to_dict_は項目を省かない固定の形() -> None:
    minimal = ResultEnvelope(
        "j",
        JobStatus.QUEUED,
        MessageType.SNS_POST,
        GenerationMode.GENERATE,
        "x",
        STYLE,
        T0,
        T0,
    )
    assert list(minimal.to_dict()) == list(_envelope().to_dict())
    assert list(minimal.to_dict()) == [
        "job_id",
        "parent_job_id",
        "status",
        "message_type",
        "generation_mode",
        "platform",
        "style_parameters",
        "proofread_level",
        "reference_messages",
        "candidates",
        "warnings",
        "error",
        "correlation_id",
        "created_at",
        "updated_at",
    ]
    assert minimal.to_dict()["candidates"] == []


def test_値オブジェクトは不変() -> None:
    with pytest.raises(FrozenInstanceError):
        STYLE.tone = "x"  # type: ignore[misc]


def test_event_info_related_urls_round_trip_and_default_for_old_data() -> None:
    from message_api.domain.models import RelatedUrl

    event = EventInfo(event_name="x", related_urls=(RelatedUrl("申込", "https://e.com", True),))
    assert EventInfo.from_dict(event.to_dict()) == event
    assert EventInfo.from_dict({"event_name": "x"}).related_urls == ()


def test_event_info_schedule_tentative_round_trip_and_default_for_old_data() -> None:
    event = EventInfo(event_name="x", schedule_tentative=True)
    assert EventInfo.from_dict(event.to_dict()) == event
    assert EventInfo.from_dict({"event_name": "x"}).schedule_tentative is False


def test_job_input_content_instruction_round_trip_and_default_for_old_data() -> None:
    from message_api.domain.models import JobInput

    job_input = JobInput(content_instruction="案内")
    assert JobInput.from_dict(job_input.to_dict()) == job_input
    assert JobInput.from_dict({}).content_instruction is None


def test_job_input_hashtag_settings_round_trip_and_default_for_old_data() -> None:
    from message_api.domain.models import JobInput

    job_input = JobInput(
        fixed_hashtags=("#a", "#b"),
        allow_additional_hashtags=True,
        reserved_length=20,
        hashtag_count_explicit=True,
    )
    assert JobInput.from_dict(job_input.to_dict()) == job_input
    old = JobInput.from_dict({})
    assert old.fixed_hashtags == () and old.reserved_length == 0


def test_project_context_round_trip_and_default_for_old_data() -> None:
    from message_api.domain.models import JobInput, ProjectContext, RelatedUrl

    project = ProjectContext(
        name="n",
        description="d",
        related_urls=(RelatedUrl("公式", "https://e.com"),),
        hashtags=("#a",),
    )
    job_input = JobInput(project_context=project)
    assert JobInput.from_dict(job_input.to_dict()) == job_input
    assert JobInput.from_dict({}).project_context is None
