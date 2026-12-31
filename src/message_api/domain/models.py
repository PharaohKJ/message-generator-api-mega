"""ドメインの値オブジェクト。

すべて不変（frozen dataclass）で、AWS にも I/O にも依存しない。
各型は ``to_dict`` / ``from_dict`` を持ち、DynamoDB への保存と API の応答に使う。
dict は JSON 互換の値（str・int・bool・None・list・dict）だけを持つ。

型の取り決め:
- 本文の位置（Change や ConsistencyWarning の start / end）は Unicode コードポイント単位の整数。
- 日時はタイムゾーン付きの datetime（dict では ISO 8601 の文字列）。
- ID は文字列。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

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
)

Dict = dict[str, Any]


def _dt_to_str(value: datetime) -> str:
    """タイムゾーン付きの datetime を ISO 8601 の文字列にする。"""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime にはタイムゾーンが必要です")
    return value.isoformat()


def _dt_from_str(value: str) -> datetime:
    """ISO 8601 の文字列をタイムゾーン付きの datetime に戻す。"""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("日時にはタイムゾーンの指定が必要です")
    return parsed


def _opt_dt_to_str(value: datetime | None) -> str | None:
    return None if value is None else _dt_to_str(value)


def _opt_dt_from_str(value: str | None) -> datetime | None:
    return None if value is None else _dt_from_str(value)


@dataclass(frozen=True)
class StyleParameters:
    """文章のスタイルを決める 6 項目（Glossary: Style_Parameters）。"""

    tone: str
    writing_style: str
    length: str
    emoji_amount: str
    hashtag_count: int
    output_language: str

    def to_dict(self) -> Dict:
        return {
            "tone": self.tone,
            "writing_style": self.writing_style,
            "length": self.length,
            "emoji_amount": self.emoji_amount,
            "hashtag_count": self.hashtag_count,
            "output_language": self.output_language,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StyleParameters:
        return cls(
            tone=data["tone"],
            writing_style=data["writing_style"],
            length=data["length"],
            emoji_amount=data["emoji_amount"],
            hashtag_count=data["hashtag_count"],
            output_language=data["output_language"],
        )


@dataclass(frozen=True)
class StylePreset:
    """あらかじめ定義した Style_Parameters の組み合わせ（要件 6.1）。"""

    preset_id: str
    display_name: str
    description: str
    parameters: StyleParameters
    is_default: bool = False

    def to_dict(self) -> Dict:
        return {
            "preset_id": self.preset_id,
            "display_name": self.display_name,
            "description": self.description,
            "parameters": self.parameters.to_dict(),
            "is_default": self.is_default,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> StylePreset:
        return cls(
            preset_id=data["preset_id"],
            display_name=data["display_name"],
            description=data["description"],
            parameters=StyleParameters.from_dict(data["parameters"]),
            is_default=data["is_default"],
        )


@dataclass(frozen=True)
class PlatformProfile:
    """Platform ごとの制約の定義（要件 7.1）。

    ``count_method`` と ``url_count_method`` は数え方の識別子。具体的な値の定義と
    数える関数は、文字数を数える関数のタスクで決める。
    """

    max_length: int
    count_method: str
    max_hashtags: int
    url_count_method: str

    def to_dict(self) -> Dict:
        return {
            "max_length": self.max_length,
            "count_method": self.count_method,
            "max_hashtags": self.max_hashtags,
            "url_count_method": self.url_count_method,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PlatformProfile:
        return cls(
            max_length=data["max_length"],
            count_method=data["count_method"],
            max_hashtags=data["max_hashtags"],
            url_count_method=data["url_count_method"],
        )


@dataclass(frozen=True)
class Platform:
    """投稿先の SNS。ID、表示名、Platform_Profile を持つ。"""

    platform_id: str
    display_name: str
    profile: PlatformProfile

    def to_dict(self) -> Dict:
        return {
            "platform_id": self.platform_id,
            "display_name": self.display_name,
            "profile": self.profile.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Platform:
        return cls(
            platform_id=data["platform_id"],
            display_name=data["display_name"],
            profile=PlatformProfile.from_dict(data["profile"]),
        )


@dataclass(frozen=True)
class RelatedUrl:
    """ラベルつきの関連 URL（REQ-05）。``primary`` が真の URL は本文に必須として照合する。"""

    label: str
    url: str
    primary: bool = False

    def to_dict(self) -> Dict:
        return {"label": self.label, "url": self.url, "primary": self.primary}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RelatedUrl:
        return cls(label=data["label"], url=data["url"], primary=bool(data.get("primary", False)))


@dataclass(frozen=True)
class EventInfo:
    """イベントに関する情報（要件 3.2）。

    ``extra_items`` は追加項目（キーと値の組）で、入力の順序を保つ。
    """

    event_ref: str | None = None
    event_name: str | None = None
    start_at: datetime | None = None
    end_at: datetime | None = None
    venue: str | None = None
    summary: str | None = None
    url: str | None = None
    audience: str | None = None
    organizer: str | None = None
    extra_items: tuple[tuple[str, str], ...] = ()
    related_urls: tuple[RelatedUrl, ...] = ()
    schedule_tentative: bool = False

    def to_dict(self) -> Dict:
        return {
            "event_ref": self.event_ref,
            "event_name": self.event_name,
            "start_at": _opt_dt_to_str(self.start_at),
            "end_at": _opt_dt_to_str(self.end_at),
            "venue": self.venue,
            "summary": self.summary,
            "url": self.url,
            "audience": self.audience,
            "organizer": self.organizer,
            "extra_items": [{"key": k, "value": v} for k, v in self.extra_items],
            "related_urls": [r.to_dict() for r in self.related_urls],
            "schedule_tentative": self.schedule_tentative,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EventInfo:
        return cls(
            event_ref=data.get("event_ref"),
            event_name=data.get("event_name"),
            start_at=_opt_dt_from_str(data.get("start_at")),
            end_at=_opt_dt_from_str(data.get("end_at")),
            venue=data.get("venue"),
            summary=data.get("summary"),
            url=data.get("url"),
            audience=data.get("audience"),
            organizer=data.get("organizer"),
            extra_items=tuple((item["key"], item["value"]) for item in data.get("extra_items", [])),
            related_urls=tuple(RelatedUrl.from_dict(r) for r in data.get("related_urls") or ()),
            schedule_tentative=bool(data.get("schedule_tentative", False)),
        )


@dataclass(frozen=True)
class ProjectContext:
    """イベントが属するプロジェクト（シリーズ・ブランド・公式アカウント）の共通情報（REQ-09）。

    Event_Info とは分けて渡し、プロジェクト全体の背景と個別イベントの詳細を混同させない。
    ``related_urls`` は本文にあっても不一致にしない URL として使う（記載は必須にしない）。
    ``hashtags`` はプロジェクトの公式ハッシュタグで、生成の参考として渡す（本文への反映は
    ``fixed_hashtags`` で指定する）。
    """

    name: str | None = None
    description: str | None = None
    related_urls: tuple[RelatedUrl, ...] = ()
    hashtags: tuple[str, ...] = ()

    def to_dict(self) -> Dict:
        return {
            "name": self.name,
            "description": self.description,
            "related_urls": [r.to_dict() for r in self.related_urls],
            "hashtags": list(self.hashtags),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ProjectContext:
        return cls(
            name=data.get("name"),
            description=data.get("description"),
            related_urls=tuple(RelatedUrl.from_dict(r) for r in data.get("related_urls") or ()),
            hashtags=tuple(data.get("hashtags") or ()),
        )


@dataclass(frozen=True)
class Change:
    """校正の変更 1 件（要件 5.3）。start と end は Draft_Message 内のコードポイント位置。"""

    before: str
    after: str
    start: int
    end: int
    kind: ChangeKind
    reason: str

    def to_dict(self) -> Dict:
        return {
            "before": self.before,
            "after": self.after,
            "start": self.start,
            "end": self.end,
            "kind": self.kind.value,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Change:
        return cls(
            before=data["before"],
            after=data["after"],
            start=data["start"],
            end=data["end"],
            kind=ChangeKind(data["kind"]),
            reason=data["reason"],
        )


@dataclass(frozen=True)
class BulletReflection:
    """Bullet_Points の 1 項目の反映状況。index は先頭を 1 とする項目の番号（要件 4.3）。"""

    index: int
    status: ReflectionStatus

    def to_dict(self) -> Dict:
        return {"index": self.index, "status": self.status.value}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BulletReflection:
        return cls(index=data["index"], status=ReflectionStatus(data["status"]))


# 旧版が保存した照合項目名（内部のフィールド名）と、OpenAPI の入力項目名の対応
_LEGACY_EVENT_FIELDS = {"start_at": "starts_at", "end_at": "ends_at"}


@dataclass(frozen=True)
class ConsistencyWarning:
    """日付・時刻・URL が Event_Info と食い違う、または記載がないことを示す警告（要件 12.5）。

    ``event_values`` は不一致のとき同じ種類の値をすべて含み、記載漏れのとき該当する 1 件を含む。
    ``event_fields`` は ``event_values`` と同じ順の項目名の配列で、``event_field`` はそれを
    カンマでつないだ文字列（項目名は OpenAPI の入力項目名にそろえる）。
    ``value_type`` から ``end`` までは種別が不一致のときだけ値を持つ。
    """

    kind: ConsistencyKind
    target: ConsistencyTarget
    event_field: str
    event_values: tuple[str, ...]
    value_type: ConsistencyValueType | None = None
    matched_text: str | None = None
    start: int | None = None
    end: int | None = None
    event_fields: tuple[str, ...] = ()
    # 根拠の出どころ（例 ``event.starts_at``、``info:会場``）と、その値。``expected_values`` と
    # 同じ順で対応する。新しい構造の警告が持つ。
    sources: tuple[str, ...] = ()
    expected_values: tuple[str, ...] = ()
    message: str | None = None

    def __post_init__(self) -> None:
        # event_fields を省いて作ったとき（保存済みの旧データを含む）は event_field から補う。
        # 旧データの内部名（start_at、end_at）は OpenAPI の入力項目名にそろえる。
        # event_fields が明示されているときは、追加項目のキー（start_at など）を含めてそのまま使う。
        if not self.event_fields and self.event_field:
            fields = tuple(_LEGACY_EVENT_FIELDS.get(f, f) for f in self.event_field.split(","))
            object.__setattr__(self, "event_fields", fields)
            object.__setattr__(self, "event_field", ",".join(fields))

    def to_dict(self) -> Dict:
        return {
            "kind": self.kind.value,
            "target": self.target.value,
            "event_field": self.event_field,
            "event_fields": list(self.event_fields),
            "event_values": list(self.event_values),
            "value_type": None if self.value_type is None else self.value_type.value,
            "matched_text": self.matched_text,
            "start": self.start,
            "end": self.end,
            "sources": list(self.sources),
            "expected_values": list(self.expected_values),
            "message": self.message,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ConsistencyWarning:
        value_type = data.get("value_type")
        return cls(
            kind=ConsistencyKind(data.get("kind", ConsistencyKind.MISMATCH.value)),
            target=ConsistencyTarget(data["target"]),
            event_field=data.get("event_field", ""),
            event_fields=tuple(data.get("event_fields") or ()),
            event_values=tuple(data.get("event_values") or ()),
            value_type=None if value_type is None else ConsistencyValueType(value_type),
            matched_text=data.get("matched_text"),
            start=data.get("start"),
            end=data.get("end"),
            sources=tuple(data.get("sources") or ()),
            expected_values=tuple(data.get("expected_values") or ()),
            message=data.get("message"),
        )


@dataclass(frozen=True)
class Warning:  # noqa: A001 - 要件の用語に合わせ、組み込みの Warning を隠す
    """警告 1 件。

    ``details`` には種別ごとの数値など（上限、実際の値、不足した件数）を JSON 互換の値で入れる。
    種別が consistency のときは ``consistency`` に Consistency_Warning を持つ。
    """

    kind: WarningKind
    message: str
    details: Mapping[str, Any] | None = None
    consistency: ConsistencyWarning | None = None

    def to_dict(self) -> Dict:
        return {
            "kind": self.kind.value,
            "message": self.message,
            "details": None if self.details is None else dict(self.details),
            "consistency": None if self.consistency is None else self.consistency.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Warning:
        details = data.get("details")
        consistency = data.get("consistency")
        return cls(
            kind=WarningKind(data["kind"]),
            message=data["message"],
            details=None if details is None else dict(details),
            consistency=None if consistency is None else ConsistencyWarning.from_dict(consistency),
        )


@dataclass(frozen=True)
class Candidate:
    """投稿文の案 1 件（要件 3.8、4.3、5.3）。

    ``bullet_reflections`` は from_bullets のとき、``changes`` は proofread のときだけ値を持つ。
    該当しないモードでは None とする。proofread で直す箇所がなければ ``changes`` は空のタプル。
    """

    candidate_id: str
    body: str
    hashtags: tuple[str, ...]
    length: int
    warnings: tuple[Warning, ...] = ()
    bullet_reflections: tuple[BulletReflection, ...] | None = None
    changes: tuple[Change, ...] | None = None

    def to_dict(self) -> Dict:
        return {
            "candidate_id": self.candidate_id,
            "body": self.body,
            "hashtags": list(self.hashtags),
            "length": self.length,
            "warnings": [w.to_dict() for w in self.warnings],
            "bullet_reflections": (
                None
                if self.bullet_reflections is None
                else [r.to_dict() for r in self.bullet_reflections]
            ),
            "changes": None if self.changes is None else [c.to_dict() for c in self.changes],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Candidate:
        reflections = data.get("bullet_reflections")
        changes = data.get("changes")
        return cls(
            candidate_id=data["candidate_id"],
            body=data["body"],
            hashtags=tuple(data["hashtags"]),
            length=data["length"],
            warnings=tuple(Warning.from_dict(w) for w in data["warnings"]),
            bullet_reflections=(
                None
                if reflections is None
                else tuple(BulletReflection.from_dict(r) for r in reflections)
            ),
            changes=None if changes is None else tuple(Change.from_dict(c) for c in changes),
        )


@dataclass(frozen=True)
class ReferenceMessage:
    """実際に使った Reference_Message（要件 9.7）。"""

    method: ReferenceMethod
    body: str
    candidate_id: str | None = None

    def to_dict(self) -> Dict:
        return {
            "method": self.method.value,
            "candidate_id": self.candidate_id,
            "body": self.body,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ReferenceMessage:
        return cls(
            method=ReferenceMethod(data["method"]),
            body=data["body"],
            candidate_id=data.get("candidate_id"),
        )


@dataclass(frozen=True)
class ErrorItem:
    """入力の問題 1 件（要件 14.2）。

    ``error_code`` と ``supported_values`` は、
    invalid_request 以外のコードに当たる問題のときだけ持つ。
    """

    field: str
    reason: str
    error_code: ErrorCode | None = None
    supported_values: tuple[str, ...] | None = None

    def to_dict(self) -> Dict:
        return {
            "field": self.field,
            "reason": self.reason,
            "error_code": None if self.error_code is None else self.error_code.value,
            "supported_values": (
                None if self.supported_values is None else list(self.supported_values)
            ),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ErrorItem:
        code = data.get("error_code")
        supported = data.get("supported_values")
        return cls(
            field=data["field"],
            reason=data["reason"],
            error_code=None if code is None else ErrorCode(code),
            supported_values=None if supported is None else tuple(supported),
        )


@dataclass(frozen=True)
class ErrorBody:
    """エラー応答と Result_Envelope のエラーの共通形式（要件 14.1、17.10）。"""

    error_code: ErrorCode
    message: str
    retryable: bool
    job_id: str | None = None
    errors: tuple[ErrorItem, ...] = ()

    def to_dict(self) -> Dict:
        return {
            "error_code": self.error_code.value,
            "message": self.message,
            "retryable": self.retryable,
            "job_id": self.job_id,
            "errors": [e.to_dict() for e in self.errors],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ErrorBody:
        return cls(
            error_code=ErrorCode(data["error_code"]),
            message=data["message"],
            retryable=data["retryable"],
            job_id=data.get("job_id"),
            errors=tuple(ErrorItem.from_dict(e) for e in data.get("errors", [])),
        )


@dataclass(frozen=True)
class JobInput:
    """Generation_Job の入力（再生成で引き継ぐ項目を含む）。"""

    event_info: EventInfo | None = None
    bullet_points: tuple[str, ...] | None = None
    draft_message: str | None = None
    style_preset_id: str | None = None
    style_instruction: str | None = None
    additional_instruction: str | None = None
    candidate_count: int | None = None
    target_candidate_id: str | None = None
    include_event_url: str | None = None
    content_instruction: str | None = None
    fixed_hashtags: tuple[str, ...] = ()
    allow_additional_hashtags: bool = False
    reserved_length: int = 0
    hashtag_count_explicit: bool = False
    project_context: ProjectContext | None = None

    def to_dict(self) -> Dict:
        return {
            "event_info": None if self.event_info is None else self.event_info.to_dict(),
            "bullet_points": None if self.bullet_points is None else list(self.bullet_points),
            "draft_message": self.draft_message,
            "style_preset_id": self.style_preset_id,
            "style_instruction": self.style_instruction,
            "additional_instruction": self.additional_instruction,
            "candidate_count": self.candidate_count,
            "target_candidate_id": self.target_candidate_id,
            "include_event_url": self.include_event_url,
            "content_instruction": self.content_instruction,
            "fixed_hashtags": list(self.fixed_hashtags),
            "allow_additional_hashtags": self.allow_additional_hashtags,
            "reserved_length": self.reserved_length,
            "hashtag_count_explicit": self.hashtag_count_explicit,
            "project_context": (
                None if self.project_context is None else self.project_context.to_dict()
            ),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> JobInput:
        event_info = data.get("event_info")
        bullets = data.get("bullet_points")
        return cls(
            event_info=None if event_info is None else EventInfo.from_dict(event_info),
            bullet_points=None if bullets is None else tuple(bullets),
            draft_message=data.get("draft_message"),
            style_preset_id=data.get("style_preset_id"),
            style_instruction=data.get("style_instruction"),
            additional_instruction=data.get("additional_instruction"),
            candidate_count=data.get("candidate_count"),
            target_candidate_id=data.get("target_candidate_id"),
            include_event_url=data.get("include_event_url"),
            content_instruction=data.get("content_instruction"),
            fixed_hashtags=tuple(data.get("fixed_hashtags") or ()),
            allow_additional_hashtags=bool(data.get("allow_additional_hashtags", False)),
            reserved_length=int(data.get("reserved_length") or 0),
            hashtag_count_explicit=bool(data.get("hashtag_count_explicit", False)),
            project_context=(
                None
                if data.get("project_context") is None
                else ProjectContext.from_dict(data["project_context"])
            ),
        )


@dataclass(frozen=True)
class GenerationJob:
    """生成・校正・再生成の 1 回の依頼（Glossary: Generation_Job、design のデータモデル）。"""

    job_id: str
    api_client_id: str
    owner_id: str
    status: JobStatus
    message_type: MessageType
    generation_mode: GenerationMode
    platform: str
    input: JobInput
    style_parameters: StyleParameters
    created_at: datetime
    updated_at: datetime
    delivery_mode: DeliveryMode = DeliveryMode.SYNC
    proofread_level: ProofreadLevel | None = None
    reference_messages: tuple[ReferenceMessage, ...] = ()
    parent_job_id: str | None = None
    correlation_id: str | None = None
    model_id: str | None = None
    template_version: str | None = None
    compared_candidate_ids: tuple[str, ...] = ()
    warnings: tuple[Warning, ...] = ()
    error: ErrorBody | None = None

    def to_dict(self) -> Dict:
        return {
            "job_id": self.job_id,
            "api_client_id": self.api_client_id,
            "owner_id": self.owner_id,
            "status": self.status.value,
            "message_type": self.message_type.value,
            "generation_mode": self.generation_mode.value,
            "platform": self.platform,
            "input": self.input.to_dict(),
            "style_parameters": self.style_parameters.to_dict(),
            "created_at": _dt_to_str(self.created_at),
            "updated_at": _dt_to_str(self.updated_at),
            "delivery_mode": self.delivery_mode.value,
            "proofread_level": None if self.proofread_level is None else self.proofread_level.value,
            "reference_messages": [r.to_dict() for r in self.reference_messages],
            "parent_job_id": self.parent_job_id,
            "correlation_id": self.correlation_id,
            "model_id": self.model_id,
            "template_version": self.template_version,
            "compared_candidate_ids": list(self.compared_candidate_ids),
            "warnings": [w.to_dict() for w in self.warnings],
            "error": None if self.error is None else self.error.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GenerationJob:
        level = data.get("proofread_level")
        error = data.get("error")
        return cls(
            job_id=data["job_id"],
            api_client_id=data["api_client_id"],
            owner_id=data["owner_id"],
            status=JobStatus(data["status"]),
            message_type=MessageType(data["message_type"]),
            generation_mode=GenerationMode(data["generation_mode"]),
            platform=data["platform"],
            input=JobInput.from_dict(data["input"]),
            style_parameters=StyleParameters.from_dict(data["style_parameters"]),
            created_at=_dt_from_str(data["created_at"]),
            updated_at=_dt_from_str(data["updated_at"]),
            delivery_mode=DeliveryMode(data.get("delivery_mode", DeliveryMode.SYNC.value)),
            proofread_level=None if level is None else ProofreadLevel(level),
            reference_messages=tuple(
                ReferenceMessage.from_dict(r) for r in data.get("reference_messages", [])
            ),
            parent_job_id=data.get("parent_job_id"),
            correlation_id=data.get("correlation_id"),
            model_id=data.get("model_id"),
            template_version=data.get("template_version"),
            compared_candidate_ids=tuple(data.get("compared_candidate_ids", [])),
            warnings=tuple(Warning.from_dict(w) for w in data.get("warnings", [])),
            error=None if error is None else ErrorBody.from_dict(error),
        )


@dataclass(frozen=True)
class ResultEnvelope:
    """Generation_Job の結果を表す共通の形式（要件 17.3）。

    同期レスポンス、202 の応答、Job_ID による取得、コールバック、Completion_Event の
    どれでも、``to_dict`` が返す同じ項目名・型の 1 つの形を使う。
    項目がない場合も、キーを省かず None または空のリストで示す。
    """

    job_id: str
    status: JobStatus
    message_type: MessageType
    generation_mode: GenerationMode
    platform: str
    style_parameters: StyleParameters
    created_at: datetime
    updated_at: datetime
    parent_job_id: str | None = None
    proofread_level: ProofreadLevel | None = None
    reference_messages: tuple[ReferenceMessage, ...] = ()
    candidates: tuple[Candidate, ...] = ()
    warnings: tuple[Warning, ...] = ()
    error: ErrorBody | None = None
    correlation_id: str | None = None

    def to_dict(self) -> Dict:
        return {
            "job_id": self.job_id,
            "parent_job_id": self.parent_job_id,
            "status": self.status.value,
            "message_type": self.message_type.value,
            "generation_mode": self.generation_mode.value,
            "platform": self.platform,
            "style_parameters": self.style_parameters.to_dict(),
            "proofread_level": None if self.proofread_level is None else self.proofread_level.value,
            "reference_messages": [r.to_dict() for r in self.reference_messages],
            "candidates": [c.to_dict() for c in self.candidates],
            "warnings": [w.to_dict() for w in self.warnings],
            "error": None if self.error is None else self.error.to_dict(),
            "correlation_id": self.correlation_id,
            "created_at": _dt_to_str(self.created_at),
            "updated_at": _dt_to_str(self.updated_at),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ResultEnvelope:
        level = data.get("proofread_level")
        error = data.get("error")
        return cls(
            job_id=data["job_id"],
            parent_job_id=data.get("parent_job_id"),
            status=JobStatus(data["status"]),
            message_type=MessageType(data["message_type"]),
            generation_mode=GenerationMode(data["generation_mode"]),
            platform=data["platform"],
            style_parameters=StyleParameters.from_dict(data["style_parameters"]),
            proofread_level=None if level is None else ProofreadLevel(level),
            reference_messages=tuple(
                ReferenceMessage.from_dict(r) for r in data.get("reference_messages", [])
            ),
            candidates=tuple(Candidate.from_dict(c) for c in data.get("candidates", [])),
            warnings=tuple(Warning.from_dict(w) for w in data.get("warnings", [])),
            error=None if error is None else ErrorBody.from_dict(error),
            correlation_id=data.get("correlation_id"),
            created_at=_dt_from_str(data["created_at"]),
            updated_at=_dt_from_str(data["updated_at"]),
        )


# --- Project・Event・Info・Document（プロジェクト・イベント中心の構造） ---
# 入力の上限（requirements「入力の上限」）。文字数は Unicode コードポイントで数える。
OWNER_ID_MAX = 128
NAME_MAX = 200
TAG_MAX_LENGTH = 50
TAGS_PER_TARGET_MAX = 20
TAGS_SEARCH_MAX = 5
INFO_KEY_MAX = 100
INFO_VALUE_MAX = 2_000
INFO_COUNT_MAX = 100
INFO_ON_CREATE_MAX = 50
DOCUMENT_TITLE_MAX = 200
DOCUMENT_BODY_MAX = 10_000
DOCUMENT_COUNT_MAX = 20
# Context_Budget と、Document の切り詰めの規則（design「Context の組み立て」）。
CONTEXT_BUDGET_CHARS = 12_000
CONTEXT_DOCUMENT_CAP_CHARS = 4_000
CONTEXT_MIN_PARTIAL_CHARS = 300


@dataclass(frozen=True)
class Scope:
    """データの区分。(API_Client, Owner_ID) の組で、すべての保存と取得はこの組の中で行う。"""

    client_id: str
    owner_id: str


@dataclass(frozen=True)
class Target:
    """Info と Document の持ち主。``event_id`` が None なら Project、あれば Event。"""

    project_id: str
    event_id: str | None = None


@dataclass(frozen=True)
class Project:
    """プロジェクト。``tags`` は正規化済みで昇順。``version`` は更新のたびに 1 増える。"""

    project_id: str
    name: str
    tags: tuple[str, ...]
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Event:
    """プロジェクトに属するイベント。``starts_at`` と ``ends_at`` はタイムゾーンつき。"""

    event_id: str
    project_id: str
    name: str
    starts_at: datetime | None
    ends_at: datetime | None
    tags: tuple[str, ...]
    version: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class InfoItem:
    """キーとバリューの情報。key は同じ持ち主の中で一意。"""

    key: str
    value: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Document:
    """説明文などの文書。"""

    document_id: str
    title: str
    body: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ContextSources:
    """Context の組み立てに使う、保存済みの材料。Event を指定しないときは event 側が空。"""

    project: Project
    event: Event | None
    project_info: tuple[InfoItem, ...]
    event_info: tuple[InfoItem, ...]
    project_documents: tuple[Document, ...]
    event_documents: tuple[Document, ...]
