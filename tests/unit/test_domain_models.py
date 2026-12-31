"""ドメインの列挙・状態遷移・値オブジェクトの単体テスト。"""

from __future__ import annotations

import itertools
import json
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta, timezone

import pytest

from message_api.domain.enums import (
    ChangeKind,
    ConsistencyTarget,
    ConsistencyValueType,
    ErrorCode,
    GenerationMode,
    JobStatus,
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
    ContextSummary,
    ErrorBody,
    ErrorItem,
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
    assert [r.value for r in ReflectionStatus] == ["reflected", "not_reflected"]
    assert ErrorCode.CONTENT_POLICY_VIOLATION.value == "content_policy_violation"
    assert ErrorCode.CONTENT_CHECK_UNAVAILABLE.value == "content_check_unavailable"
    assert {w.value for w in WarningKind} >= {"length_exceeded", "consistency", "context_truncated"}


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
    ConsistencyTarget.CANDIDATE,
    ConsistencyValueType.DATE,
    "5月11日",
    3,
    8,
    ("event.starts_at", "info:締切"),
    ("2025-05-10 (土) 14:00 (+09:00)", "2025-05-10"),
    "本文の日付「5月11日」が根拠のどれとも一致しません",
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
CONTEXT = ContextSummary(
    budget_chars=12_000,
    used_chars=300,
    included_counts={
        "event_info": 1,
        "project_info": 2,
        "event_document": 0,
        "project_document": 1,
    },
    truncated_items=({"kind": "project_document", "name": "説明文"},),
    omitted_items=({"kind": "project_document", "name": "活動報告"},),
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
        project_id="prj_1",
        status=JobStatus.FAILED,
        generation_mode=GenerationMode.PROOFREAD,
        platform="x",
        input=JobInput(
            instruction="告知する",
            event_id="evt_1",
            bullet_points=("a", "b"),
            draft_message="下書き",
            style_preset_id="default",
            additional_instruction="短く",
            candidate_count=3,
            target_candidate_id="c1",
            max_length=100,
            hashtag_count_explicit=True,
        ),
        style_parameters=STYLE,
        created_at=T0,
        updated_at=T1,
        proofread_level=ProofreadLevel.STANDARD,
        reference_messages=(REF, REF_DIRECT),
        parent_job_id="j0",
        correlation_id="corr",
        model_id="model",
        template_version="v1",
        compared_candidate_ids=("c0",),
        warnings=(WARNING_PLAIN,),
        context=CONTEXT,
        error=ERROR,
    )


def _envelope() -> ResultEnvelope:
    return ResultEnvelope(
        job_id="j1",
        parent_job_id="j0",
        status=JobStatus.SUCCEEDED,
        project_id="prj_1",
        event_id="evt_1",
        generation_mode=GenerationMode.FROM_BULLETS,
        platform="x",
        instruction="告知する",
        style_parameters=STYLE,
        proofread_level=None,
        reference_messages=(REF,),
        candidates=(CANDIDATE_BULLETS, CANDIDATE_PROOF, CANDIDATE_NO_CHANGE),
        warnings=(WARNING_PLAIN,),
        context=CONTEXT,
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
        CONTEXT,
        CHANGE,
        BulletReflection(1, ReflectionStatus.REFLECTED),
        CONSISTENCY,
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
    assert GenerationJob.from_dict(_job().to_dict()).created_at == T0
    restored = GenerationJob.from_dict({**_job().to_dict(), "created_at": "2025-05-10T05:00:00Z"})
    assert restored.created_at == datetime(2025, 5, 10, 5, tzinfo=UTC)


def test_タイムゾーンなしの日時は拒否する() -> None:
    naive = datetime(2025, 5, 10, 14, 0)
    with pytest.raises(ValueError):
        GenerationJob(**{**_job().__dict__, "created_at": naive}).to_dict()
    with pytest.raises(ValueError):
        GenerationJob.from_dict({**_job().to_dict(), "created_at": "2025-05-10T14:00:00"})


def test_result_envelope_の_to_dict_は項目を省かない固定の形() -> None:
    minimal = ResultEnvelope(
        "j", JobStatus.QUEUED, "prj_1", GenerationMode.GENERATE, "x", STYLE, T0, T0
    )
    assert list(minimal.to_dict()) == list(_envelope().to_dict())
    assert list(minimal.to_dict()) == [
        "job_id",
        "parent_job_id",
        "project_id",
        "event_id",
        "status",
        "generation_mode",
        "platform",
        "instruction",
        "style_parameters",
        "proofread_level",
        "reference_messages",
        "candidates",
        "warnings",
        "context",
        "error",
        "correlation_id",
        "created_at",
        "updated_at",
    ]
    assert minimal.to_dict()["candidates"] == []
    assert minimal.to_dict()["context"] is None


def test_値オブジェクトは不変() -> None:
    with pytest.raises(FrozenInstanceError):
        STYLE.tone = "x"  # type: ignore[misc]


def test_context_summary_の_truncated_は切り詰めか省略があるときだけ真() -> None:
    counts = {"event_info": 0, "project_info": 0, "event_document": 0, "project_document": 0}
    assert ContextSummary(100, 10, counts).truncated is False
    assert ContextSummary(100, 10, counts, truncated_items=({"kind": "k", "name": "n"},)).truncated
    assert ContextSummary(100, 10, counts, omitted_items=({"kind": "k", "name": "n"},)).truncated
    assert CONTEXT.to_dict()["truncated"] is True


def test_job_input_は古い項目を持たないデータでも既定値で読める() -> None:
    restored = JobInput.from_dict({})
    assert restored == JobInput()
    assert restored.instruction is None and restored.max_length is None
