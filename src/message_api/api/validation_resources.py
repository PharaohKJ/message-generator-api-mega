"""リソース（Project・Event・Info・Document・Tag 検索）の入力の検証。

JSON を解釈した値（dict など）とクエリを受け取り、型付きのリクエストオブジェクトに変換する。
AWS にも I/O にも依存しない純粋な関数だけを置く。方針は ``validation.py`` と同じで、
見つけた問題はすべて集めて 1 回の ``invalid_request`` にまとめ、文字数はコードポイントで数える。
未知の項目は 400 にする（``errors`` に項目名）。

収集の部品（``_Collector``、``_read_str`` など）は ``validation.py`` のものを使う。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from message_api.api.validation import (
    ID_FIELD_MAX,
    _Collector,
    _ensure_object,
    _parse_aware_datetime,
    _read_object,
    _read_str,
)
from message_api.domain.counting import count_code_points
from message_api.domain.models import (
    DOCUMENT_BODY_MAX,
    DOCUMENT_TITLE_MAX,
    INFO_KEY_MAX,
    INFO_ON_CREATE_MAX,
    INFO_VALUE_MAX,
    NAME_MAX,
    OWNER_ID_MAX,
)
from message_api.domain.tags import InvalidTagError, normalize_search_tags, normalize_tags

# 一覧の件数の範囲と既定値（design「共通の規則」）
LIMIT_MIN = 1
LIMIT_MAX = 100
LIMIT_DEFAULT = 50
CURSOR_MAX = 4_096

_DIGITS = re.compile(r"[0-9]+")

# Info の key に使える半角の記号。このほかに、文字（漢字、かな、英字など。全角を含む）、数字、
# ``_``（正規表現の ``\w``）を使える。RFC 3986 の非予約文字（英数字と ``- . _ ~``）から ``.`` を
# 除いたものに当たる。key はパスの 1 セグメントとして送られるので、クライアントやゲートウェイが
# 区切りや別の文字として扱いうる文字は使えなくする（design「{key} のパスの扱い」）。
# - ``.``: ``.`` と ``..`` のセグメントは、RFC 3986 の正規化でパスから取り除かれる
#   （``DELETE .../info/..`` が ``DELETE /v1/projects/{project_id}/`` として届く）。
# - 予約文字（``: @ [ ] ! $ & ' ( ) * + , ; =`` と ``/ ? #``）: ``;`` をパスのパラメータの区切り、
#   ``+`` を空白として扱うクライアントやサーバーがあり、解釈が分かれる。
# - 半角の空白と ``< > { } | ^`` など: パスにそのまま書けず、エンコードの仕方（空白なら ``%20`` と
#   ``+``）がクライアントで分かれる。
# 使える文字は、すべて Powertools のルートのパラメータにも一致する。
INFO_KEY_SYMBOLS = "-~"
_INFO_KEY_CHAR = re.compile(r"[\w" + re.escape(INFO_KEY_SYMBOLS) + "]")
_INFO_KEY_RULE = (
    "使えるのは、文字（漢字、かな、英字など。全角を含む）、数字、_、半角の記号 "
    + " ".join(INFO_KEY_SYMBOLS)
    + " です"
)


@dataclass(frozen=True)
class ListQuery:
    """一覧・検索のクエリ。``tags`` は正規化済みで昇順。"""

    limit: int = LIMIT_DEFAULT
    cursor: str | None = None
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProjectCreate:
    name: str
    tags: tuple[str, ...] = ()
    info: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ProjectUpdate:
    """渡した項目だけを持つ。None は「渡していない」。"""

    name: str | None = None
    tags: tuple[str, ...] | None = None


@dataclass(frozen=True)
class EventCreate:
    name: str
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    tags: tuple[str, ...] = ()
    info: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class EventUpdate:
    """``changes`` は、渡した項目（name、starts_at、ends_at、tags）だけを持つ。

    starts_at と ends_at は、null を渡すと値が None で入る（消す指定）。
    """

    changes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DocumentCreate:
    title: str
    body: str


@dataclass(frozen=True)
class DocumentUpdate:
    title: str | None = None
    body: str | None = None


def _raise(c: _Collector) -> None:
    c.raise_if_any()


def _has_control(text: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in text)


# ---- owner_id、パスの値 ----


def validate_owner_id(value: str | None) -> str:
    """クエリの ``owner_id`` を検証する（1〜128 文字、制御文字と ``#`` を含まない）。"""
    c = _Collector()
    if value is None or value == "":
        c.invalid("owner_id", "必須の項目です")
    else:
        length = count_code_points(value)
        if length > OWNER_ID_MAX:
            c.invalid("owner_id", f"{OWNER_ID_MAX} 文字以下でなければなりません")
        elif "#" in value or _has_control(value):
            c.invalid("owner_id", "# と制御文字は使えません")
    _raise(c)
    assert value is not None
    return value


def is_info_key_char(ch: str) -> bool:
    """1 文字が Info の key に使える文字か。"""
    return _INFO_KEY_CHAR.fullmatch(ch) is not None


def info_key_problem(key: str) -> str | None:
    """Info の key が規則に合わないときの理由を返す（合うなら None）。"""
    length = count_code_points(key)
    if length < 1:
        return "空文字列は指定できません"
    if length > INFO_KEY_MAX:
        return f"{INFO_KEY_MAX} 文字以下でなければなりません"
    if "/" in key or "%" in key:
        return "/ と % は使えません"
    if _has_control(key):
        return "制御文字は使えません"
    if key != key.strip():
        return "前後に空白を置けません"
    unusable = [ch for ch in dict.fromkeys(key) if not is_info_key_char(ch)]
    if unusable:
        shown = "".join(f"「{ch}」" for ch in unusable)
        return f"使えない文字 {shown} を含みます。{_INFO_KEY_RULE}"
    return None


def validate_info_key(key: str) -> str:
    """パスの ``{key}``（復号済み）を検証する。"""
    problem = info_key_problem(key)
    if problem is not None:
        c = _Collector()
        c.invalid("key", problem)
        _raise(c)
    return key


# ---- クエリ ----


def validate_list_query(
    params: Mapping[str, Sequence[str]], *, require_tags: bool = False
) -> ListQuery:
    """一覧・検索のクエリ（``limit``、``cursor``、``tag``）を検証する。

    Args:
        params: クエリの名前と値の並び（同じ名前を複数指定できる）。
        require_tags: True なら、``tag`` を 1 個以上必要とする（``GET /v1/events``）。
    """
    c = _Collector()
    limit = LIMIT_DEFAULT
    raw_limit = params.get("limit")
    if raw_limit:
        text = raw_limit[0]
        if _DIGITS.fullmatch(text) and LIMIT_MIN <= int(text) <= LIMIT_MAX:
            limit = int(text)
        else:
            c.invalid("limit", f"{LIMIT_MIN} 以上 {LIMIT_MAX} 以下の整数でなければなりません")
    cursor: str | None = None
    raw_cursor = params.get("cursor")
    if raw_cursor:
        cursor = raw_cursor[0]
        if not 1 <= len(cursor) <= CURSOR_MAX:
            c.invalid("cursor", "cursor が正しくありません")
            cursor = None
    tags: tuple[str, ...] = ()
    raw_tags = params.get("tag") or ()
    try:
        tags = normalize_search_tags(raw_tags)
    except InvalidTagError as exc:
        c.invalid("tag", str(exc))
    if require_tags and not raw_tags:
        c.invalid("tag", "1 個以上指定してください")
    _raise(c)
    return ListQuery(limit=limit, cursor=cursor, tags=tags)


# ---- 本文の項目 ----


def _reject_unknown(c: _Collector, body: Mapping[str, Any], allowed: frozenset[str]) -> None:
    for name in body:
        if name not in allowed:
            c.invalid(str(name), "未知の項目です")


def _read_name(c: _Collector, body: Mapping[str, Any], *, required: bool) -> str | None:
    """``name`` を読む。前後の空白は除き、空白だけは不可。PATCH で null は不可。"""
    if "name" in body and body["name"] is None:
        c.invalid("name", "null は指定できません")
        return None
    value = _read_str(c, body, "name", "name", min_len=1, max_len=NAME_MAX, required=required)
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        c.invalid("name", "空白だけは指定できません")
        return None
    return stripped


def _read_tags(c: _Collector, body: Mapping[str, Any]) -> tuple[str, ...] | None:
    """``tags`` を読んで正規化する。渡されていなければ None。"""
    if "tags" not in body:
        return None
    raw = body["tags"]
    if raw is None:
        c.invalid("tags", "null は指定できません")
        return None
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        c.invalid("tags", "文字列の配列でなければなりません")
        return None
    try:
        return normalize_tags(raw)
    except InvalidTagError as exc:
        c.invalid("tags", str(exc))
        return None


def _read_info_value(c: _Collector, value: Any, field_name: str) -> str | None:
    if not isinstance(value, str):
        c.invalid(field_name, "文字列でなければなりません")
        return None
    length = count_code_points(value)
    if length < 1:
        c.invalid(field_name, "空文字列は指定できません")
        return None
    if length > INFO_VALUE_MAX:
        c.invalid(field_name, f"{INFO_VALUE_MAX} 文字以下でなければなりません")
        return None
    return value


def _read_info_on_create(c: _Collector, body: Mapping[str, Any]) -> tuple[tuple[str, str], ...]:
    """作成時の ``info``（key: value のオブジェクト）を読む。"""
    raw = _read_object(c, body, "info", "info")
    if raw is None:
        return ()
    if len(raw) > INFO_ON_CREATE_MAX:
        c.invalid("info", f"{INFO_ON_CREATE_MAX} 件以下でなければなりません")
        return ()
    items: list[tuple[str, str]] = []
    for key, value in raw.items():
        field_name = f"info.{key}"
        problem = info_key_problem(key)
        if problem is not None:
            c.invalid(field_name, f"key が正しくありません: {problem}")
            continue
        text = _read_info_value(c, value, field_name)
        if text is not None:
            items.append((key, text))
    return tuple(items)


def _read_optional_datetime(
    c: _Collector, body: Mapping[str, Any], name: str
) -> tuple[bool, datetime | None]:
    """日時の項目を読む。戻り値は (渡されたか, 値)。null は (True, None)。"""
    if name not in body:
        return False, None
    raw = body[name]
    if raw is None:
        return True, None
    if not isinstance(raw, str):
        c.invalid(name, "文字列でなければなりません")
        return True, None
    parsed, reason = _parse_aware_datetime(raw)
    if parsed is None:
        c.invalid(name, reason or "日時として解釈できません")
    return True, parsed


def check_event_period(c: _Collector, starts_at: datetime | None, ends_at: datetime | None) -> None:
    """``ends_at`` が ``starts_at`` より前なら問題を集める。"""
    if starts_at is not None and ends_at is not None and ends_at < starts_at:
        c.invalid("ends_at", "starts_at 以降の日時でなければなりません")


# ---- 公開する検証関数 ----

_PROJECT_CREATE_FIELDS = frozenset({"name", "tags", "info"})
_PROJECT_UPDATE_FIELDS = frozenset({"name", "tags"})
_EVENT_CREATE_FIELDS = frozenset({"name", "starts_at", "ends_at", "tags", "info"})
_EVENT_UPDATE_FIELDS = frozenset({"name", "starts_at", "ends_at", "tags"})
_DOCUMENT_CREATE_FIELDS = frozenset({"title", "body"})
_DOCUMENT_UPDATE_FIELDS = frozenset({"title", "body"})


def validate_project_create(body: Any) -> ProjectCreate:
    """``POST /v1/projects`` の本文を検証する。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _PROJECT_CREATE_FIELDS)
    name = _read_name(c, obj, required=True)
    tags = _read_tags(c, obj)
    info = _read_info_on_create(c, obj)
    _raise(c)
    assert name is not None
    return ProjectCreate(name=name, tags=tags or (), info=info)


def validate_project_update(body: Any) -> ProjectUpdate:
    """``PATCH /v1/projects/{project_id}`` の本文を検証する。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _PROJECT_UPDATE_FIELDS)
    name = _read_name(c, obj, required=False)
    tags = _read_tags(c, obj)
    _raise(c)
    return ProjectUpdate(name=name, tags=tags)


def validate_event_create(body: Any) -> EventCreate:
    """``POST /v1/projects/{project_id}/events`` の本文を検証する。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _EVENT_CREATE_FIELDS)
    name = _read_name(c, obj, required=True)
    _, starts_at = _read_optional_datetime(c, obj, "starts_at")
    _, ends_at = _read_optional_datetime(c, obj, "ends_at")
    check_event_period(c, starts_at, ends_at)
    tags = _read_tags(c, obj)
    info = _read_info_on_create(c, obj)
    _raise(c)
    assert name is not None
    return EventCreate(name=name, starts_at=starts_at, ends_at=ends_at, tags=tags or (), info=info)


def validate_event_update(body: Any) -> EventUpdate:
    """``PATCH .../events/{event_id}`` の本文を検証する。

    ``starts_at`` と ``ends_at`` の前後の検査は、片方だけを渡す場合に変更後の組で行う必要が
    あるので、両方を渡したときだけここで行い、残りは app 層が行う。
    """
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _EVENT_UPDATE_FIELDS)
    changes: dict[str, Any] = {}
    name = _read_name(c, obj, required=False)
    if name is not None:
        changes["name"] = name
    given_start, starts_at = _read_optional_datetime(c, obj, "starts_at")
    given_end, ends_at = _read_optional_datetime(c, obj, "ends_at")
    if given_start:
        changes["starts_at"] = starts_at
    if given_end:
        changes["ends_at"] = ends_at
    if given_start and given_end:
        check_event_period(c, starts_at, ends_at)
    tags = _read_tags(c, obj)
    if tags is not None:
        changes["tags"] = tags
    _raise(c)
    return EventUpdate(changes=changes)


def validate_info_put(body: Any) -> str:
    """``PUT .../info/{key}`` の本文（``{"value": "..."}``）を検証し、value を返す。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, frozenset({"value"}))
    value: str | None = None
    if "value" not in obj or obj["value"] is None:
        c.invalid("value", "必須の項目です")
    else:
        value = _read_info_value(c, obj["value"], "value")
    _raise(c)
    assert value is not None
    return value


def validate_document_create(body: Any) -> DocumentCreate:
    """``POST .../documents`` の本文を検証する。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _DOCUMENT_CREATE_FIELDS)
    title = _read_str(
        c, obj, "title", "title", min_len=1, max_len=DOCUMENT_TITLE_MAX, required=True
    )
    text = _read_str(c, obj, "body", "body", min_len=1, max_len=DOCUMENT_BODY_MAX, required=True)
    _raise(c)
    assert title is not None
    assert text is not None
    return DocumentCreate(title=title, body=text)


def validate_document_update(body: Any) -> DocumentUpdate:
    """``PATCH .../documents/{document_id}`` の本文を検証する。"""
    obj = _ensure_object(body)
    c = _Collector()
    _reject_unknown(c, obj, _DOCUMENT_UPDATE_FIELDS)
    for name in ("title", "body"):
        if name in obj and obj[name] is None:
            c.invalid(name, "null は指定できません")
    title = _read_str(c, obj, "title", "title", min_len=1, max_len=DOCUMENT_TITLE_MAX)
    text = _read_str(c, obj, "body", "body", min_len=1, max_len=DOCUMENT_BODY_MAX)
    _raise(c)
    return DocumentUpdate(title=title, body=text)


def is_valid_path_id(value: str) -> bool:
    """パスの ID（``project_id`` など）が 1〜128 文字か。"""
    return 1 <= len(value) <= ID_FIELD_MAX
