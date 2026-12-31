"""生成・校正・再生成のリクエスト本文の検証（要件 3、4、5、6、9、10.5、14、15.1、17、20）。

JSON を解釈した値（dict など）を受け取り、型付きのリクエストオブジェクトに変換する。
AWS にも I/O にも依存しない純粋な関数だけを置く。

検証の方針:
- 見つけた問題はすべて集め、1 回の応答にまとめて返す（要件 14.2）。
- 問題の項目名は、リクエスト内で一意に特定できる名前にする。
  ネストは ``.``、配列の要素は 0 起点の ``[n]`` で示す（例: ``bullet_points[2]``）。
  項目名は OpenAPI 定義の名前に合わせる。
- 文字数は Unicode コードポイントの数で判定する（要件 14.10）。
- 値が JSON の null の項目は、省略されたものとして扱う。
- 未知の項目と、廃止した項目は 400 invalid_request にする（項目名を ``errors`` に示す）。
- ``owner_id`` はクエリ、``Idempotency-Key`` はヘッダ、``project_id`` と ``job_id`` はパスで受け、
  この本文の検証には含めない。
- 問題のエラーコードは、unsupported_value に当たるものを別に持つ。コードの異なる問題が混在する
  場合は invalid_request を返し、invalid_request 以外の問題には、項目名と理由に加えて、コードと
  対応する値の一覧を付ける（要件 14.2）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from message_api.domain.counting import count_code_points
from message_api.domain.enums import ErrorCode, GenerationMode, ProofreadLevel
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem

# ---- 上限と下限（要件の番号を併記） ----
OWNER_ID_MAX = 128  # 要件 2.2
IDEMPOTENCY_KEY_MAX = 255  # 要件 15.1
CORRELATION_ID_MAX = 128  # 要件 2.8
CANDIDATE_COUNT_MIN = 1  # 要件 3.10
CANDIDATE_COUNT_MAX = 5
DEFAULT_CANDIDATE_COUNT = 3  # 要件 3.6
INSTRUCTION_MAX = 2000
BULLET_POINTS_MIN = 1  # 要件 4.2
BULLET_POINTS_MAX = 20
BULLET_POINT_MAX_LENGTH = 200
DRAFT_MESSAGE_MAX = 5000  # 要件 5.2
REFERENCE_MESSAGES_MAX = 5  # 要件 9.3
REFERENCE_BODY_MAX = 5000  # 要件 9.4
ID_FIELD_MAX = 128  # style_preset_id、candidate_id、event_id の長さ
STYLE_VALUE_MAX = 64  # Style_Parameters の文字列項目の長さ（OpenAPI の maxLength）
DEFAULT_PLATFORM = "x"

# Style_Parameters のうち、選択肢から選ぶ文字列の項目（要件 6.2）
_STYLE_CHOICE_FIELDS = ("tone", "writing_style", "length", "emoji_amount", "output_language")

# 廃止した入力項目。送られたら、未知の項目とは別の理由で 400 にする。
RETIRED_FIELDS = frozenset(
    {
        "event_info",
        "project_context",
        "fixed_hashtags",
        "allow_additional_hashtags",
        "reserved_length",
        "include_event_url",
        "content_instruction",
        "style_instruction",
        "schedule_tentative",
        "related_urls",
        "generation_mode",
        "message_type",
        "delivery_mode",
        "owner_id",
        "idempotency_key",
        "additional_instruction",
    }
)

_GENERATION_FIELDS = frozenset(
    {
        "instruction",
        "event_id",
        "platform",
        "candidate_count",
        "bullet_points",
        "draft_message",
        "proofread_level",
        "style_preset_id",
        "style_parameters",
        "max_length",
        "reference_messages",
        "correlation_id",
    }
)
_REGENERATION_FIELDS = frozenset(
    {
        "instruction",
        "candidate_id",
        "style_parameters",
        "style_preset_id",
        "candidate_count",
        "reference_messages",
        "correlation_id",
    }
)

# タイムゾーン付きの ISO 8601 の日時（時差は Z か ±hh:mm）
_ISO_AWARE = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:[Zz]|[+-]\d{2}:\d{2})"
)
_ISO_NAIVE = re.compile(r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?")
_FRACTION = re.compile(r"(\.\d{6})\d+")


@dataclass(frozen=True)
class ValidationContext:
    """検証に使う設定データ。

    Attributes:
        platform_ids: 提供している Platform の ID の一覧（要件 7.2）。
        style_options: Style_Parameters の項目ごとの選択肢（要件 6.11）。
            項目名は tone、writing_style、length、emoji_amount、output_language。
            キーがない項目は選択肢を検査しない。
    """

    platform_ids: Sequence[str]
    style_options: Mapping[str, Sequence[str]]

    @classmethod
    def of(
        cls,
        platform_ids: Sequence[str],
        style_options: Mapping[str, Sequence[str]] | None = None,
    ) -> ValidationContext:
        """style_options を省略できる生成関数。"""
        return cls(platform_ids=tuple(platform_ids), style_options=style_options or {})


@dataclass(frozen=True)
class StyleOverrides:
    """リクエストで個別に指定された Style_Parameters。未指定の項目は None。"""

    tone: str | None = None
    writing_style: str | None = None
    length: str | None = None
    emoji_amount: str | None = None
    hashtag_count: int | None = None
    output_language: str | None = None

    def to_mapping(self) -> dict[str, Any]:
        """``resolve_style`` の overrides に渡せる辞書（未指定の項目を含めない）。"""
        values = {
            "tone": self.tone,
            "writing_style": self.writing_style,
            "length": self.length,
            "emoji_amount": self.emoji_amount,
            "hashtag_count": self.hashtag_count,
            "output_language": self.output_language,
        }
        return {k: v for k, v in values.items() if v is not None}


@dataclass(frozen=True)
class ReferenceInput:
    """Reference_Message の指定。candidate_id か body のどちらか一方だけを持つ（要件 9.1、9.2）。"""

    candidate_id: str | None = None
    body: str | None = None


@dataclass(frozen=True)
class GenerationRequest:
    """検証済みの生成・校正の依頼（POST /v1/projects/{project_id}/generation-jobs）。

    ``generation_mode`` は ``bullet_points`` と ``draft_message`` の有無で決まる（どちらもなければ
    generate、``bullet_points`` があれば from_bullets、``draft_message`` があれば proofread）。
    省略された項目は既定値で埋める（platform は x、proofread のときの proofread_level は
    standard、generate と from_bullets の candidate_count は 3）。
    proofread のとき candidate_count は None（Candidate は 1 件。要件 5.1）。
    """

    generation_mode: GenerationMode
    platform: str
    instruction: str | None = None
    event_id: str | None = None
    correlation_id: str | None = None
    bullet_points: tuple[str, ...] | None = None
    draft_message: str | None = None
    proofread_level: ProofreadLevel | None = None
    style_preset_id: str | None = None
    style_overrides: StyleOverrides = StyleOverrides()
    max_length: int | None = None
    candidate_count: int | None = None
    reference_messages: tuple[ReferenceInput, ...] = ()
    # 検証前の本文。Idempotency-Key の指紋（要件 15.7）を、省略値の補完前の本文で計算する。
    raw_body: Mapping[str, Any] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class RegenerationRequest:
    """検証済みの再生成の依頼。

    パスは ``/v1/projects/{project_id}/generation-jobs/{job_id}/regenerations``。項目はすべて任意。
    ``instruction`` は追加の指示。``reference_messages`` が None のときは元の Generation_Job の
    一覧を引き継ぎ、空のタプルを含む値のときは一覧の全体を置き換える（要件 10.3）。
    ``candidate_count`` が None のときは元の値を引き継ぐ。
    """

    instruction: str | None = None
    correlation_id: str | None = None
    candidate_id: str | None = None
    style_preset_id: str | None = None
    style_overrides: StyleOverrides = StyleOverrides()
    candidate_count: int | None = None
    reference_messages: tuple[ReferenceInput, ...] | None = None
    raw_body: Mapping[str, Any] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class _Issue:
    """検出した問題 1 件（内部用）。"""

    field: str
    reason: str
    code: ErrorCode
    supported_values: tuple[str, ...] | None = None


class _Collector:
    """問題を集める入れ物。"""

    def __init__(self) -> None:
        self.issues: list[_Issue] = []

    def invalid(self, field: str, reason: str) -> None:
        """invalid_request に当たる問題を追加する。"""
        self.issues.append(_Issue(field, reason, ErrorCode.INVALID_REQUEST))

    def unsupported(self, field: str, reason: str, supported: Sequence[str]) -> None:
        """unsupported_value に当たる問題を追加する（要件 14.4）。"""
        self.issues.append(_Issue(field, reason, ErrorCode.UNSUPPORTED_VALUE, tuple(supported)))

    def raise_if_any(self) -> None:
        """問題があれば ApiError を送出する。"""
        if not self.issues:
            return
        codes = {issue.code for issue in self.issues}
        if len(codes) == 1:
            code = next(iter(codes))
        else:
            # コードの異なる問題が混在するときは invalid_request を優先する（要件 14.2）
            code = ErrorCode.INVALID_REQUEST
        items = tuple(_to_error_item(issue) for issue in self.issues)
        raise ApiError(build_error(code, _summary_message(code, len(items)), errors=items))


def _to_error_item(issue: _Issue) -> ErrorItem:
    """問題を ErrorItem にする。invalid_request 以外にはコードと対応する値の一覧を付ける。"""
    if issue.code is ErrorCode.INVALID_REQUEST:
        return ErrorItem(field=issue.field, reason=issue.reason)
    return ErrorItem(
        field=issue.field,
        reason=issue.reason,
        error_code=issue.code,
        supported_values=issue.supported_values,
    )


def _summary_message(code: ErrorCode, count: int) -> str:
    """エラー全体の説明文。"""
    if code is ErrorCode.UNSUPPORTED_VALUE:
        return "対応していない値が指定されています。errors に項目と対応している値を示します"
    return f"リクエストに {count} 件の問題があります。errors に項目と理由を示します"


# ---- 項目の読み取り ----


def _read_str(
    c: _Collector,
    obj: Mapping[str, Any],
    key: str,
    field: str,
    *,
    min_len: int = 0,
    max_len: int | None = None,
    required: bool = False,
) -> str | None:
    """文字列の項目を読む。問題があれば集めて None を返す。"""
    value = obj.get(key)
    if value is None:
        if required:
            c.invalid(field, "必須の項目です")
        return None
    if not isinstance(value, str):
        c.invalid(field, "文字列でなければなりません")
        return None
    length = count_code_points(value)
    if length < min_len:
        reason = (
            "空文字列は指定できません"
            if length == 0
            else f"{min_len} 文字以上でなければなりません（現在 {length} 文字）"
        )
        c.invalid(field, reason)
        return None
    if max_len is not None and length > max_len:
        c.invalid(field, f"{max_len} 文字以下でなければなりません（現在 {length} 文字）")
        return None
    return value


def _read_bool(c: _Collector, obj: Mapping[str, Any], key: str, field: str) -> bool | None:
    """真偽値の項目を読む。"""
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, bool):
        c.invalid(field, "真偽値でなければなりません")
        return None
    return value


def _read_int(
    c: _Collector,
    obj: Mapping[str, Any],
    key: str,
    field: str,
    *,
    minimum: int,
    maximum: int | None = None,
) -> int | None:
    """整数の項目を読む。bool と小数は整数として扱わない。"""
    value = obj.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        c.invalid(field, "整数でなければなりません")
        return None
    if value < minimum or (maximum is not None and value > maximum):
        bound = f"{minimum} 以上 {maximum} 以下" if maximum is not None else f"{minimum} 以上"
        c.invalid(field, f"{bound}の整数でなければなりません")
        return None
    return value


def _read_object(
    c: _Collector, obj: Mapping[str, Any], key: str, field: str
) -> Mapping[str, Any] | None:
    """オブジェクトの項目を読む。"""
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, dict):
        c.invalid(field, "オブジェクトでなければなりません")
        return None
    return value


def _read_array(c: _Collector, obj: Mapping[str, Any], key: str, field: str) -> list[Any] | None:
    """配列の項目を読む。"""
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        c.invalid(field, "配列でなければなりません")
        return None
    return value


def _parse_aware_datetime(text: str) -> tuple[datetime | None, str | None]:
    """タイムゾーン付きの ISO 8601 の日時を解釈する。失敗したときは (None, 理由) を返す。"""
    if _ISO_NAIVE.fullmatch(text):
        return None, "タイムゾーンの指定（Z または +09:00 のような時差）が必要です"
    if not _ISO_AWARE.fullmatch(text):
        return None, "タイムゾーン付きの ISO 8601 形式の日時ではありません"
    normalized = text.replace("t", "T", 1)
    if normalized[-1] in "zZ":
        normalized = normalized[:-1] + "+00:00"
    normalized = _FRACTION.sub(r"\1", normalized)
    try:
        return datetime.fromisoformat(normalized), None
    except ValueError:
        return None, "存在しない日時です"


def _read_datetime(c: _Collector, obj: Mapping[str, Any], key: str, field: str) -> datetime | None:
    """日時の項目を読む。"""
    text = _read_str(c, obj, key, field)
    if text is None:
        return None
    parsed, reason = _parse_aware_datetime(text)
    if parsed is None:
        c.invalid(field, reason or "日時として解釈できません")
    return parsed


def _read_bullet_points(
    c: _Collector, body: Mapping[str, Any], *, required: bool
) -> tuple[str, ...] | None:
    """Bullet_Points を検証する（要件 4.2、4.6）。項目の番号は reason にも先頭 1 起点で示す。"""
    items = _read_array(c, body, "bullet_points", "bullet_points")
    if items is None:
        if required:
            c.invalid("bullet_points", "必須の項目です")
        return None
    if len(items) < BULLET_POINTS_MIN or len(items) > BULLET_POINTS_MAX:
        c.invalid(
            "bullet_points",
            f"{BULLET_POINTS_MIN} 項目以上 {BULLET_POINTS_MAX} 項目以下でなければなりません"
            f"（現在 {len(items)} 項目）",
        )
    values: list[str] = []
    for i, item in enumerate(items):
        field = f"bullet_points[{i}]"
        where = f"先頭から {i + 1} 番目の項目"
        if not isinstance(item, str):
            c.invalid(field, f"{where}は文字列でなければなりません")
            continue
        length = count_code_points(item)
        if not item.strip():
            reason = "空文字列" if length == 0 else "空白文字だけ"
            c.invalid(field, f"{where}が{reason}です。空白以外の文字を含めてください")
            continue
        if length > BULLET_POINT_MAX_LENGTH:
            c.invalid(
                field,
                f"{where}は {BULLET_POINT_MAX_LENGTH} 文字以下でなければなりません"
                f"（現在 {length} 文字）",
            )
            continue
        values.append(item)
    return tuple(values)


def _read_draft_message(c: _Collector, body: Mapping[str, Any], *, required: bool) -> str | None:
    """Draft_Message を検証する（要件 5.2、5.12）。"""
    return _read_str(
        c,
        body,
        "draft_message",
        "draft_message",
        min_len=1,
        max_len=DRAFT_MESSAGE_MAX,
        required=required,
    )


def _read_style_overrides(
    c: _Collector, body: Mapping[str, Any], ctx: ValidationContext
) -> StyleOverrides:
    """個別指定の Style_Parameters を検証する（要件 6.2、6.11）。"""
    raw = _read_object(c, body, "style_parameters", "style_parameters")
    if raw is None:
        return StyleOverrides()
    texts: dict[str, str | None] = {}
    for name in _STYLE_CHOICE_FIELDS:
        field = f"style_parameters.{name}"
        value = _read_str(c, raw, name, field, max_len=STYLE_VALUE_MAX)
        options = ctx.style_options.get(name)
        if value is not None and options is not None and value not in options:
            c.unsupported(field, f"対応していない値です: {value}", tuple(options))
            value = None
        texts[name] = value
    hashtag_count = _read_hashtag_count(c, raw)
    return StyleOverrides(
        tone=texts["tone"],
        writing_style=texts["writing_style"],
        length=texts["length"],
        emoji_amount=texts["emoji_amount"],
        hashtag_count=hashtag_count,
        output_language=texts["output_language"],
    )


def _read_hashtag_count(c: _Collector, raw: Mapping[str, Any]) -> int | None:
    """ハッシュタグの数を読む。負の整数は unsupported_value（要件 6.11）。"""
    field = "style_parameters.hashtag_count"
    value = raw.get("hashtag_count")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        c.invalid(field, "整数でなければなりません")
        return None
    if value < 0:
        c.unsupported(field, f"負の値は指定できません: {value}", ("0 以上の整数",))
        return None
    return value


def _read_reference_messages(
    c: _Collector, body: Mapping[str, Any]
) -> tuple[ReferenceInput, ...] | None:
    """Reference_Message の一覧を検証する（要件 9.3、9.4）。省略されたときは None。"""
    items = _read_array(c, body, "reference_messages", "reference_messages")
    if items is None:
        return None
    if len(items) > REFERENCE_MESSAGES_MAX:
        c.invalid(
            "reference_messages",
            f"{REFERENCE_MESSAGES_MAX} 件以下でなければなりません（現在 {len(items)} 件）",
        )
    refs: list[ReferenceInput] = []
    for i, item in enumerate(items):
        field = f"reference_messages[{i}]"
        if not isinstance(item, dict):
            c.invalid(field, "オブジェクトでなければなりません")
            continue
        has_id = item.get("candidate_id") is not None
        has_body = item.get("body") is not None
        if has_id == has_body:
            c.invalid(field, "candidate_id か body のどちらか一方だけを指定してください")
            continue
        if has_id:
            candidate_id = _read_str(
                c, item, "candidate_id", f"{field}.candidate_id", min_len=1, max_len=ID_FIELD_MAX
            )
            if candidate_id is not None:
                refs.append(ReferenceInput(candidate_id=candidate_id))
        else:
            text = _read_str(
                c, item, "body", f"{field}.body", min_len=1, max_len=REFERENCE_BODY_MAX
            )
            if text is not None:
                refs.append(ReferenceInput(body=text))
    return tuple(refs)


def _read_enum(
    c: _Collector,
    body: Mapping[str, Any],
    key: str,
    values: Sequence[str],
    *,
    required: bool = False,
) -> str | None:
    """列挙の項目を読む。型の不一致は invalid_request、選択肢外の値は unsupported_value。"""
    value = body.get(key)
    if value is None:
        if required:
            c.invalid(key, "必須の項目です")
        return None
    if not isinstance(value, str):
        c.invalid(key, "文字列でなければなりません")
        return None
    if value not in values:
        c.unsupported(key, f"対応していない値です: {value}", tuple(values))
        return None
    return value


def _ensure_object(body: Any) -> Mapping[str, Any]:
    """リクエスト本文が JSON オブジェクトであることを確かめる。"""
    if isinstance(body, dict):
        return body
    c = _Collector()
    c.invalid("body", "リクエスト本文は JSON オブジェクトでなければなりません")
    c.raise_if_any()
    raise AssertionError("到達しない")  # pragma: no cover


def _reject_unknown(c: _Collector, body: Mapping[str, Any], allowed: frozenset[str]) -> None:
    """許す項目にない名前を問題にする。廃止した項目は、廃止したことを理由に示す。"""
    for name in body:
        if name in allowed:
            continue
        if name in RETIRED_FIELDS:
            c.invalid(str(name), "廃止した項目、または別の場所で指定する項目です")
        else:
            c.invalid(str(name), "未知の項目です")


def _read_platform(c: _Collector, obj: Mapping[str, Any], ctx: ValidationContext) -> str:
    """Platform の ID を検証する。省略は x。一覧にない ID は unsupported_value（要件 7.2）。"""
    value = obj.get("platform")
    if value is None:
        return DEFAULT_PLATFORM
    if not isinstance(value, str):
        c.invalid("platform", "文字列でなければなりません")
        return DEFAULT_PLATFORM
    if value not in ctx.platform_ids:
        c.unsupported("platform", f"対応していない Platform です: {value}", tuple(ctx.platform_ids))
        return DEFAULT_PLATFORM
    return value


def _read_instruction(c: _Collector, obj: Mapping[str, Any], *, required: bool) -> str | None:
    """指示文を読む。1〜2,000 文字で、空白だけは不可。"""
    text = _read_str(
        c, obj, "instruction", "instruction", min_len=1, max_len=INSTRUCTION_MAX, required=required
    )
    if text is not None and not text.strip():
        c.invalid("instruction", "空白文字だけの指示は指定できません")
        return None
    return text


def _read_optional_id(c: _Collector, obj: Mapping[str, Any], key: str) -> str | None:
    return _read_str(c, obj, key, key, min_len=1, max_len=ID_FIELD_MAX)


# ---- 公開する検証関数 ----


def validate_generation_request(body: Any, ctx: ValidationContext) -> GenerationRequest:
    """生成・校正のリクエスト本文を検証して GenerationRequest にする。

    Args:
        body: JSON として解釈したリクエスト本文。
        ctx: Platform の一覧と Style_Parameters の選択肢。

    Raises:
        ApiError: 問題を検出したとき。検出したすべての問題を errors に含める。
    """
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _GENERATION_FIELDS)

    bullet_points = _read_bullet_points(c, obj, required=False)
    draft_message = _read_draft_message(c, obj, required=False)
    if obj.get("bullet_points") is not None and obj.get("draft_message") is not None:
        c.invalid("draft_message", "bullet_points と同時には指定できません")
    if draft_message is not None:
        mode = GenerationMode.PROOFREAD
    elif bullet_points is not None:
        mode = GenerationMode.FROM_BULLETS
    else:
        mode = GenerationMode.GENERATE

    instruction = _read_instruction(c, obj, required=mode is not GenerationMode.PROOFREAD)
    event_id = _read_optional_id(c, obj, "event_id")
    correlation_id = _read_str(
        c, obj, "correlation_id", "correlation_id", min_len=1, max_len=CORRELATION_ID_MAX
    )
    platform = _read_platform(c, obj, ctx)

    level_text = _read_enum(c, obj, "proofread_level", [lv.value for lv in ProofreadLevel])
    proofread_level: ProofreadLevel | None = None
    if mode is GenerationMode.PROOFREAD:
        proofread_level = ProofreadLevel(level_text) if level_text else ProofreadLevel.STANDARD
    elif obj.get("proofread_level") is not None:
        c.invalid("proofread_level", "draft_message を指定したときだけ指定できます")

    style_preset_id = _read_optional_id(c, obj, "style_preset_id")
    style_overrides = _read_style_overrides(c, obj, ctx)
    max_length = _read_int(c, obj, "max_length", "max_length", minimum=1)
    candidate_count = _read_int(
        c,
        obj,
        "candidate_count",
        "candidate_count",
        minimum=CANDIDATE_COUNT_MIN,
        maximum=CANDIDATE_COUNT_MAX,
    )
    if mode is GenerationMode.PROOFREAD:
        candidate_count = None  # 校正の Candidate は 1 件。指定は無視する
    elif candidate_count is None:
        candidate_count = DEFAULT_CANDIDATE_COUNT
    references = _read_reference_messages(c, obj) or ()

    c.raise_if_any()
    return GenerationRequest(
        generation_mode=mode,
        platform=platform,
        instruction=instruction,
        event_id=event_id,
        correlation_id=correlation_id,
        bullet_points=bullet_points,
        draft_message=draft_message,
        proofread_level=proofread_level,
        style_preset_id=style_preset_id,
        style_overrides=style_overrides,
        max_length=max_length,
        candidate_count=candidate_count,
        reference_messages=references,
        raw_body=obj,
    )


def validate_regeneration_request(body: Any, ctx: ValidationContext) -> RegenerationRequest:
    """再生成のリクエスト本文を検証して RegenerationRequest にする。項目はすべて任意。

    Raises:
        ApiError: 問題を検出したとき。検出したすべての問題を errors に含める。
    """
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _REGENERATION_FIELDS)
    instruction = _read_instruction(c, obj, required=False)
    correlation_id = _read_str(
        c, obj, "correlation_id", "correlation_id", min_len=1, max_len=CORRELATION_ID_MAX
    )
    candidate_id = _read_optional_id(c, obj, "candidate_id")
    style_preset_id = _read_optional_id(c, obj, "style_preset_id")
    style_overrides = _read_style_overrides(c, obj, ctx)
    candidate_count = _read_int(
        c,
        obj,
        "candidate_count",
        "candidate_count",
        minimum=CANDIDATE_COUNT_MIN,
        maximum=CANDIDATE_COUNT_MAX,
    )
    references = _read_reference_messages(c, obj)
    c.raise_if_any()
    return RegenerationRequest(
        instruction=instruction,
        correlation_id=correlation_id,
        candidate_id=candidate_id,
        style_preset_id=style_preset_id,
        style_overrides=style_overrides,
        candidate_count=candidate_count,
        reference_messages=references,
        raw_body=obj,
    )
