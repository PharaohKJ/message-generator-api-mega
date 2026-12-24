"""生成・校正・再生成のリクエスト本文の検証（要件 3、4、5、6、9、10.5、14、15.1、17、20）。

JSON を解釈した値（dict など）を受け取り、型付きのリクエストオブジェクトに変換する。
AWS にも I/O にも依存しない純粋な関数だけを置く。

検証の方針:
- 見つけた問題はすべて集め、1 回の応答にまとめて返す（要件 14.2）。
- 問題の項目名は、リクエスト内で一意に特定できる名前にする。
  ネストは ``.``、配列の要素は 0 起点の ``[n]`` で示す（例: ``event_info.starts_at``、
  ``bullet_points[2]``）。項目名は OpenAPI 定義の名前に合わせる。
- 文字数は Unicode コードポイントの数で判定する（要件 14.10）。
- 値が JSON の null の項目は、省略されたものとして扱う。
- 問題のエラーコードは、unsupported_value と unsupported_delivery_mode に当たるものを
  それぞれ別に持つ。コードの異なる問題が混在する場合は invalid_request を返し、
  invalid_request 以外の問題には、項目名と理由に加えて、コードと対応する値の一覧を付ける
  （要件 14.2）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlsplit

from message_api.domain.counting import count_code_points
from message_api.domain.enums import (
    DeliveryMode,
    ErrorCode,
    GenerationMode,
    MessageType,
    ProofreadLevel,
    UrlPolicy,
)
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import ErrorItem, EventInfo, ProjectContext, RelatedUrl

# ---- 上限と下限（要件の番号を併記） ----
OWNER_ID_MAX = 128  # 要件 2.2
IDEMPOTENCY_KEY_MAX = 255  # 要件 15.1
CORRELATION_ID_MAX = 128  # 要件 2.8
CANDIDATE_COUNT_MIN = 1  # 要件 3.10
CANDIDATE_COUNT_MAX = 5
DEFAULT_CANDIDATE_COUNT = 3  # 要件 3.6
BULLET_POINTS_MIN = 1  # 要件 4.2
BULLET_POINTS_MAX = 20
BULLET_POINT_MAX_LENGTH = 200
DRAFT_MESSAGE_MAX = 5000  # 要件 5.2
REFERENCE_MESSAGES_MAX = 5  # 要件 9.3
REFERENCE_BODY_MAX = 5000  # 要件 9.4
STYLE_INSTRUCTION_MAX = 500  # 要件 6.8
CONTENT_INSTRUCTION_MAX = 1000  # REQ-01
FIXED_HASHTAGS_MAX = 10  # REQ-02
FIXED_HASHTAG_MAX = 100
RESERVED_LENGTH_MAX = 10000
PROJECT_NAME_MAX = 200  # REQ-09
PROJECT_DESCRIPTION_MAX = 5000
ADDITIONAL_INSTRUCTION_MAX = 500  # 要件 10.5
ID_FIELD_MAX = 128  # style_preset_id、candidate_id の長さ
STYLE_VALUE_MAX = 64  # Style_Parameters の文字列項目の長さ（OpenAPI の maxLength）

# Event_Info の上限（要件 14.6）
EVENT_REF_MAX = 100
EVENT_NAME_MAX = 200
VENUE_MAX = 500
SUMMARY_MAX = 5000
URL_MAX = 2048
AUDIENCE_MAX = 500
ORGANIZER_MAX = 200
EXTRA_FIELDS_MAX = 20
EXTRA_KEY_MAX = 100
EXTRA_VALUE_MAX = 500
RELATED_URLS_MAX = 20  # REQ-05
RELATED_URL_LABEL_MAX = 100

# 初版が対応する Delivery_Mode（要件 17.2）
SUPPORTED_DELIVERY_MODES: tuple[DeliveryMode, ...] = (DeliveryMode.SYNC,)

# Style_Parameters のうち、選択肢から選ぶ文字列の項目（要件 6.2）
_STYLE_CHOICE_FIELDS = ("tone", "writing_style", "length", "emoji_amount", "output_language")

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
    """検証済みの生成・校正の依頼（POST /v1/generation-jobs）。

    省略された項目は既定値で埋める（message_type は sns_post、delivery_mode は sync、
    proofread のときの proofread_level は standard、
    generate と from_bullets の candidate_count は 3）。
    proofread のとき candidate_count は None（Candidate は 1 件。要件 5.1）。
    """

    generation_mode: GenerationMode
    message_type: MessageType
    owner_id: str
    idempotency_key: str
    platform: str
    delivery_mode: DeliveryMode
    correlation_id: str | None = None
    event_info: EventInfo | None = None
    bullet_points: tuple[str, ...] | None = None
    draft_message: str | None = None
    proofread_level: ProofreadLevel | None = None
    style_preset_id: str | None = None
    style_overrides: StyleOverrides = StyleOverrides()
    style_instruction: str | None = None
    content_instruction: str | None = None
    project_context: ProjectContext | None = None
    fixed_hashtags: tuple[str, ...] = ()
    allow_additional_hashtags: bool = False
    reserved_length: int = 0
    candidate_count: int | None = None
    reference_messages: tuple[ReferenceInput, ...] = ()
    include_event_url: UrlPolicy = UrlPolicy.REQUIRED
    # 検証前の本文。Idempotency_Key の指紋（要件 15.7）を、省略値の補完前の本文で計算する。
    raw_body: Mapping[str, Any] | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class RegenerationRequest:
    """検証済みの再生成の依頼（POST /v1/generation-jobs/{job_id}/regenerations）。

    ``reference_messages`` が None のときは元の Generation_Job の一覧を引き継ぎ、
    空のタプルを含む値のときは一覧の全体を置き換える（要件 10.3）。
    ``candidate_count`` が None のときは元の値を引き継ぐ。
    """

    owner_id: str
    idempotency_key: str
    additional_instruction: str
    delivery_mode: DeliveryMode
    correlation_id: str | None = None
    candidate_id: str | None = None
    style_overrides: StyleOverrides = StyleOverrides()
    candidate_count: int | None = None
    reference_messages: tuple[ReferenceInput, ...] | None = None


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

    def unsupported_delivery_mode(self, field: str, reason: str) -> None:
        """unsupported_delivery_mode に当たる問題を追加する（要件 17.2）。"""
        supported = tuple(m.value for m in SUPPORTED_DELIVERY_MODES)
        self.issues.append(_Issue(field, reason, ErrorCode.UNSUPPORTED_DELIVERY_MODE, supported))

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
    if code is ErrorCode.UNSUPPORTED_DELIVERY_MODE:
        return "対応していない Delivery_Mode が指定されています"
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


_FIXED_HASHTAG_RE = re.compile(r"[#＃]?\w+")


def _read_fixed_hashtags(c: _Collector, obj: Mapping[str, Any]) -> tuple[str, ...]:
    """固定ハッシュタグの一覧を検証する（REQ-02）。"""
    return _read_hashtag_list(c, obj, "fixed_hashtags", "fixed_hashtags")


def _read_hashtag_list(
    c: _Collector, obj: Mapping[str, Any], key: str, field_name: str
) -> tuple[str, ...]:
    """ハッシュタグの一覧を検証する（REQ-02、REQ-09）。

    先頭の ``#``（全角の ``＃`` を含む）は省いてあってもよく、結果は ``#`` つきにそろえる。
    大文字と小文字だけが違うものは同じものとして、先に書かれた方だけを残す。
    """
    items = _read_array(c, obj, key, field_name)
    if items is None:
        return ()
    if len(items) > FIXED_HASHTAGS_MAX:
        c.invalid(
            field_name,
            f"{FIXED_HASHTAGS_MAX} 件以下でなければなりません（現在 {len(items)} 件）",
        )
    tags: list[str] = []
    for i, item in enumerate(items):
        field = f"{field_name}[{i}]"
        if not isinstance(item, str):
            c.invalid(field, "文字列でなければなりません")
            continue
        text = item.strip()
        if count_code_points(text) > FIXED_HASHTAG_MAX:
            c.invalid(field, f"{FIXED_HASHTAG_MAX} 文字以下でなければなりません")
            continue
        if not _FIXED_HASHTAG_RE.fullmatch(text):
            c.invalid(field, "空白や記号を含まない、ハッシュタグの文字列でなければなりません")
            continue
        tag = "#" + text.lstrip("#＃")
        if tag.casefold() not in {t.casefold() for t in tags}:
            tags.append(tag)
    return tuple(tags)


def _read_project_context(c: _Collector, obj: Mapping[str, Any]) -> ProjectContext | None:
    """プロジェクトの共通情報を検証する（REQ-09）。項目はすべて省略できる。"""
    raw = _read_object(c, obj, "project_context", "project_context")
    if raw is None:
        return None
    name = _read_str(c, raw, "name", "project_context.name", max_len=PROJECT_NAME_MAX)
    description = _read_str(
        c, raw, "description", "project_context.description", max_len=PROJECT_DESCRIPTION_MAX
    )
    related_urls = _read_related_urls(c, raw, "project_context.related_urls")
    hashtags = _read_hashtag_list(c, raw, "hashtags", "project_context.hashtags")
    return ProjectContext(
        name=name, description=description, related_urls=related_urls, hashtags=hashtags
    )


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


def _is_http_url(text: str) -> bool:
    """http または https で始まる絶対 URL かを返す（要件 3.9）。"""
    if any(ch.isspace() or ord(ch) < 0x20 for ch in text):
        return False
    try:
        parts = urlsplit(text)
        _ = parts.port  # 不正なポート番号を検出する
        host = parts.hostname
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(host)


# ---- 部品ごとの検証 ----


def _read_event_info(
    c: _Collector, body: Mapping[str, Any], *, require_name: bool
) -> EventInfo | None:
    """Event_Info を検証して値オブジェクトにする。

    require_name が真（generate）のとき、Event_Info とイベント名を必須にし、
    空白文字だけのイベント名を欠落として扱う（要件 3.3）。
    """
    raw = body.get("event_info")
    if raw is None:
        if require_name:
            c.invalid("event_info", "必須の項目です")
        return None
    if not isinstance(raw, dict):
        c.invalid("event_info", "オブジェクトでなければなりません")
        return None

    event_ref = _read_str(c, raw, "event_ref", "event_info.event_ref", max_len=EVENT_REF_MAX)
    event_name = _read_str(
        c,
        raw,
        "event_name",
        "event_info.event_name",
        min_len=1,
        max_len=EVENT_NAME_MAX,
        required=require_name,
    )
    if require_name and event_name is not None and not event_name.strip():
        c.invalid("event_info.event_name", "空白文字だけのイベント名は指定できません")
        event_name = None
    starts_at = _read_datetime(c, raw, "starts_at", "event_info.starts_at")
    ends_at = _read_datetime(c, raw, "ends_at", "event_info.ends_at")
    if starts_at is not None and ends_at is not None and ends_at < starts_at:
        c.invalid("event_info.ends_at", "終了日時が開始日時より前になっています")
    venue = _read_str(c, raw, "venue", "event_info.venue", max_len=VENUE_MAX)
    summary = _read_str(c, raw, "summary", "event_info.summary", max_len=SUMMARY_MAX)
    url = _read_str(c, raw, "url", "event_info.url", max_len=URL_MAX)
    if url is not None and not _is_http_url(url):
        c.invalid("event_info.url", "http または https で始まる絶対 URL ではありません")
    audience = _read_str(c, raw, "audience", "event_info.audience", max_len=AUDIENCE_MAX)
    organizer = _read_str(c, raw, "organizer", "event_info.organizer", max_len=ORGANIZER_MAX)
    extra_items = _read_extra_fields(c, raw)
    related_urls = _read_related_urls(c, raw, "event_info.related_urls")
    schedule_tentative = _read_bool(c, raw, "schedule_tentative", "event_info.schedule_tentative")

    return EventInfo(
        event_ref=event_ref,
        event_name=event_name,
        start_at=starts_at,
        end_at=ends_at,
        venue=venue,
        summary=summary,
        url=url,
        audience=audience,
        organizer=organizer,
        extra_items=extra_items,
        related_urls=related_urls,
        schedule_tentative=bool(schedule_tentative),
    )


def _read_related_urls(c: _Collector, raw: Mapping[str, Any], field: str) -> tuple[RelatedUrl, ...]:
    """ラベルつきの関連 URL の一覧を検証する（REQ-05）。"""
    items = _read_array(c, raw, field.rsplit(".", 1)[-1], field)
    if items is None:
        return ()
    if len(items) > RELATED_URLS_MAX:
        c.invalid(field, f"{RELATED_URLS_MAX} 件以下でなければなりません（現在 {len(items)} 件）")
    urls: list[RelatedUrl] = []
    for i, item in enumerate(items):
        prefix = f"{field}[{i}]"
        if not isinstance(item, dict):
            c.invalid(prefix, "オブジェクトでなければなりません")
            continue
        label = _read_str(
            c,
            item,
            "label",
            f"{prefix}.label",
            min_len=1,
            max_len=RELATED_URL_LABEL_MAX,
            required=True,
        )
        url = _read_str(c, item, "url", f"{prefix}.url", max_len=URL_MAX, required=True)
        if url is not None and not _is_http_url(url):
            c.invalid(f"{prefix}.url", "http または https で始まる絶対 URL ではありません")
            url = None
        primary = _read_bool(c, item, "primary", f"{prefix}.primary")
        if label is not None and url is not None:
            urls.append(RelatedUrl(label=label, url=url, primary=bool(primary)))
    return tuple(urls)


def _read_extra_fields(c: _Collector, raw: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """Event_Info の追加項目（キーと値の組）を検証する。"""
    items = _read_array(c, raw, "extra_fields", "event_info.extra_fields")
    if items is None:
        return ()
    if len(items) > EXTRA_FIELDS_MAX:
        c.invalid(
            "event_info.extra_fields",
            f"{EXTRA_FIELDS_MAX} 組以下でなければなりません（現在 {len(items)} 組）",
        )
    pairs: list[tuple[str, str]] = []
    for i, item in enumerate(items):
        prefix = f"event_info.extra_fields[{i}]"
        if not isinstance(item, dict):
            c.invalid(prefix, "オブジェクトでなければなりません")
            continue
        key = _read_str(
            c, item, "key", f"{prefix}.key", min_len=1, max_len=EXTRA_KEY_MAX, required=True
        )
        value = _read_str(
            c, item, "value", f"{prefix}.value", max_len=EXTRA_VALUE_MAX, required=True
        )
        if key is not None and value is not None:
            pairs.append((key, value))
    return tuple(pairs)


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


def _read_delivery_mode(c: _Collector, body: Mapping[str, Any]) -> DeliveryMode:
    """Delivery_Mode を検証する（要件 17.2）。

    省略は sync。sync 以外は unsupported_delivery_mode にする。
    """
    value = body.get("delivery_mode")
    if value is None or value == DeliveryMode.SYNC.value:
        return DeliveryMode.SYNC
    shown = value if isinstance(value, str) else "（文字列以外の値）"
    c.unsupported_delivery_mode("delivery_mode", f"対応していない Delivery_Mode です: {shown}")
    return DeliveryMode.SYNC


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

    mode_text = _read_enum(
        c, obj, "generation_mode", [m.value for m in GenerationMode], required=True
    )
    mode = GenerationMode(mode_text) if mode_text is not None else None
    type_text = _read_enum(c, obj, "message_type", [t.value for t in MessageType])
    message_type = MessageType(type_text) if type_text is not None else MessageType.SNS_POST

    owner_id = _read_str(
        c, obj, "owner_id", "owner_id", min_len=1, max_len=OWNER_ID_MAX, required=True
    )
    idempotency_key = _read_str(
        c,
        obj,
        "idempotency_key",
        "idempotency_key",
        min_len=1,
        max_len=IDEMPOTENCY_KEY_MAX,
        required=True,
    )
    correlation_id = _read_str(
        c, obj, "correlation_id", "correlation_id", min_len=1, max_len=CORRELATION_ID_MAX
    )
    platform = _read_platform(c, obj, ctx)

    event_info = _read_event_info(c, obj, require_name=mode is GenerationMode.GENERATE)
    bullet_points = _read_bullet_points(c, obj, required=mode is GenerationMode.FROM_BULLETS)
    draft_message = _read_draft_message(c, obj, required=mode is GenerationMode.PROOFREAD)

    level_text = _read_enum(c, obj, "proofread_level", [lv.value for lv in ProofreadLevel])
    proofread_level: ProofreadLevel | None = None
    if mode is GenerationMode.PROOFREAD:
        proofread_level = ProofreadLevel(level_text) if level_text else ProofreadLevel.STANDARD

    style_preset_id = _read_str(
        c, obj, "style_preset_id", "style_preset_id", min_len=1, max_len=ID_FIELD_MAX
    )
    style_overrides = _read_style_overrides(c, obj, ctx)
    style_instruction = _read_str(
        c, obj, "style_instruction", "style_instruction", max_len=STYLE_INSTRUCTION_MAX
    )

    content_instruction = _read_str(
        c, obj, "content_instruction", "content_instruction", max_len=CONTENT_INSTRUCTION_MAX
    )
    if content_instruction is not None and mode is GenerationMode.PROOFREAD:
        c.invalid("content_instruction", "proofread では指定できません")
        content_instruction = None
    project_context = _read_project_context(c, obj)
    fixed_hashtags = _read_fixed_hashtags(c, obj)
    allow_additional = _read_bool(c, obj, "allow_additional_hashtags", "allow_additional_hashtags")
    reserved_length = _read_int(
        c, obj, "reserved_length", "reserved_length", minimum=0, maximum=RESERVED_LENGTH_MAX
    )
    candidate_count: int | None = None
    if mode is not GenerationMode.PROOFREAD:
        candidate_count = _read_int(
            c,
            obj,
            "candidate_count",
            "candidate_count",
            minimum=CANDIDATE_COUNT_MIN,
            maximum=CANDIDATE_COUNT_MAX,
        )
        if candidate_count is None:
            candidate_count = DEFAULT_CANDIDATE_COUNT

    references = _read_reference_messages(c, obj) or ()
    url_policy_text = _read_enum(c, obj, "include_event_url", [p.value for p in UrlPolicy])
    include_event_url = UrlPolicy(url_policy_text) if url_policy_text else UrlPolicy.REQUIRED
    delivery_mode = _read_delivery_mode(c, obj)

    c.raise_if_any()
    assert mode is not None and owner_id is not None  # noqa: S101 問題がなければ必ず値を持つ
    assert idempotency_key is not None and platform is not None  # noqa: S101
    return GenerationRequest(
        generation_mode=mode,
        message_type=message_type,
        owner_id=owner_id,
        idempotency_key=idempotency_key,
        platform=platform,
        delivery_mode=delivery_mode,
        correlation_id=correlation_id,
        event_info=event_info,
        bullet_points=bullet_points,
        draft_message=draft_message,
        proofread_level=proofread_level,
        style_preset_id=style_preset_id,
        style_overrides=style_overrides,
        style_instruction=style_instruction,
        content_instruction=content_instruction,
        project_context=project_context,
        fixed_hashtags=fixed_hashtags,
        allow_additional_hashtags=bool(allow_additional),
        reserved_length=reserved_length or 0,
        candidate_count=candidate_count,
        reference_messages=references,
        include_event_url=include_event_url,
        raw_body=obj,
    )


def validate_regeneration_request(body: Any, ctx: ValidationContext) -> RegenerationRequest:
    """再生成のリクエスト本文を検証して RegenerationRequest にする。

    Raises:
        ApiError: 問題を検出したとき。検出したすべての問題を errors に含める。
    """
    obj = _ensure_object(body)
    c = _Collector()

    owner_id = _read_str(
        c, obj, "owner_id", "owner_id", min_len=1, max_len=OWNER_ID_MAX, required=True
    )
    idempotency_key = _read_str(
        c,
        obj,
        "idempotency_key",
        "idempotency_key",
        min_len=1,
        max_len=IDEMPOTENCY_KEY_MAX,
        required=True,
    )
    correlation_id = _read_str(
        c, obj, "correlation_id", "correlation_id", min_len=1, max_len=CORRELATION_ID_MAX
    )
    additional_instruction = _read_str(
        c,
        obj,
        "additional_instruction",
        "additional_instruction",
        min_len=1,
        max_len=ADDITIONAL_INSTRUCTION_MAX,
        required=True,
    )
    candidate_id = _read_str(
        c, obj, "candidate_id", "candidate_id", min_len=1, max_len=ID_FIELD_MAX
    )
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
    delivery_mode = _read_delivery_mode(c, obj)

    c.raise_if_any()
    assert owner_id is not None and idempotency_key is not None  # noqa: S101
    assert additional_instruction is not None  # noqa: S101
    return RegenerationRequest(
        owner_id=owner_id,
        idempotency_key=idempotency_key,
        additional_instruction=additional_instruction,
        delivery_mode=delivery_mode,
        correlation_id=correlation_id,
        candidate_id=candidate_id,
        style_overrides=style_overrides,
        candidate_count=candidate_count,
        reference_messages=references,
    )


def _read_platform(c: _Collector, obj: Mapping[str, Any], ctx: ValidationContext) -> str | None:
    """Platform の ID を検証する。一覧にない ID は unsupported_value（要件 7.2、20.7）。"""
    value = obj.get("platform")
    if value is None:
        c.invalid("platform", "必須の項目です")
        return None
    if not isinstance(value, str):
        c.invalid("platform", "文字列でなければなりません")
        return None
    if value not in ctx.platform_ids:
        c.unsupported("platform", f"対応していない Platform です: {value}", tuple(ctx.platform_ids))
        return None
    return value
