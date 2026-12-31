"""リソースの入力の検証（``validation_resources.py``）のテスト（要件 1.3、2〜6）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.api.validation_resources import (
    INFO_KEY_SYMBOLS,
    info_key_problem,
    validate_document_create,
    validate_document_update,
    validate_event_create,
    validate_event_update,
    validate_info_key,
    validate_info_put,
    validate_list_query,
    validate_owner_id,
    validate_project_create,
    validate_project_update,
)
from message_api.domain.errors import ApiError


def fields(error: ApiError) -> set[str]:
    return {item.field for item in error.error.errors}


def invalid(call: Any, *args: Any, **kwargs: Any) -> ApiError:
    with pytest.raises(ApiError) as excinfo:
        call(*args, **kwargs)
    assert excinfo.value.http_status == 400
    return excinfo.value


# ---- owner_id ----


@pytest.mark.parametrize("value", ["o1", "あ" * 128, "a b"])
def test_owner_id_の正常な値(value: str) -> None:
    assert validate_owner_id(value) == value


@pytest.mark.parametrize("value", [None, "", "a" * 129, "a#b", "a\nb", "a\x00"])
def test_owner_id_の不正な値は_400(value: str | None) -> None:
    assert fields(invalid(validate_owner_id, value)) == {"owner_id"}


# ---- Info の key ----


@pytest.mark.parametrize(
    "key",
    [
        "会場",
        "a",
        "x" * 100,
        "参加_費",
        "a-b_c~d",
        "参加費_税込",
        "ハッシュタグ",
        "ＡＢＣ１２３",
        "々ー",
        "a" + INFO_KEY_SYMBOLS + "z",
    ],
)
def test_info_key_の正常な値(key: str) -> None:
    assert validate_info_key(key) == key


@pytest.mark.parametrize(
    "key", ["", "x" * 101, "a/b", "a%b", "a\tb", " a", "a ", "\u0085a", ".", ".."]
)
def test_info_key_の不正な値は_400(key: str) -> None:
    assert fields(invalid(validate_info_key, key)) == {"key"}


@pytest.mark.parametrize(
    ("key", "char"),
    [
        ("会場・アクセス", "・"),
        ("参加費（税込）", "（"),
        ("日時、場所", "、"),
        ("10〜12時", "〜"),
        ("注意！", "！"),
        ("全角\u3000空白", "\u3000"),
        ("a#b", "#"),
        ("a?b", "?"),
        ('a"b', '"'),
        ("a\\b", "\\"),
        ("a`b", "`"),
        # パスの正規化やルーティングで解釈が分かれる半角の文字
        (".", "."),
        ("..", "."),
        ("a.b", "."),
        ("参加 費", " "),
        ("参加費(税込)", "("),
        *((f"a{ch}b", ch) for ch in ":@[]!$&'()*+,;=<>{}|^"),
    ],
)
def test_info_key_に使えない文字は_400_で理由に文字を示す(key: str, char: str) -> None:
    error = invalid(validate_info_key, key)
    (item,) = error.error.errors
    assert item.field == "key"
    assert f"「{char}」" in item.reason
    assert info_key_problem(key) == item.reason


# ---- 一覧のクエリ ----


def test_一覧のクエリの既定値() -> None:
    query = validate_list_query({})
    assert (query.limit, query.cursor, query.tags) == (50, None, ())


def test_一覧のクエリは_tag_を正規化して昇順にする() -> None:
    query = validate_list_query({"limit": ["100"], "cursor": ["abc"], "tag": [" #Music ", "art"]})
    assert (query.limit, query.cursor, query.tags) == (100, "abc", ("art", "music"))


@pytest.mark.parametrize("limit", ["0", "101", "-1", "1.5", "abc", ""])
def test_limit_の範囲外は_400(limit: str) -> None:
    assert fields(invalid(validate_list_query, {"limit": [limit]})) == {"limit"}


def test_tag_の不正は_400() -> None:
    assert fields(invalid(validate_list_query, {"tag": ["a#b"]})) == {"tag"}
    assert fields(invalid(validate_list_query, {"tag": ["a", "b", "c", "d", "e", "f"]})) == {"tag"}


def test_tag_が必須の検索で_tag_がなければ_400() -> None:
    assert fields(invalid(validate_list_query, {}, require_tags=True)) == {"tag"}
    assert validate_list_query({"tag": ["a"]}, require_tags=True).tags == ("a",)


# ---- Project ----


def test_project_作成は_name_だけでよい() -> None:
    request = validate_project_create({"name": "  夏祭り  "})
    assert (request.name, request.tags, request.info) == ("夏祭り", (), ())


def test_project_作成の_tags_と_info() -> None:
    request = validate_project_create(
        {"name": "p", "tags": [" #Music ", "music", "Art"], "info": {"会場": "公園"}}
    )
    assert request.tags == ("art", "music")
    assert request.info == (("会場", "公園"),)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "   "},
        {"name": "a" * 201},
        {"name": 1},
        {"name": None},
    ],
)
def test_project_作成の_name_が不正なら_400(body: dict[str, Any]) -> None:
    assert fields(invalid(validate_project_create, body)) == {"name"}


def test_未知の項目は_400_で項目名を示す() -> None:
    error = invalid(validate_project_create, {"name": "p", "owner": "x"})
    assert fields(error) == {"owner"}


def test_問題はまとめて返す() -> None:
    error = invalid(validate_project_create, {"name": "", "tags": "x", "info": []})
    assert fields(error) == {"name", "tags", "info"}


def test_project_作成の_tag_の不正と_21_個目() -> None:
    assert fields(invalid(validate_project_create, {"name": "p", "tags": ["a#"]})) == {"tags"}
    tags = [f"t{i}" for i in range(21)]
    assert fields(invalid(validate_project_create, {"name": "p", "tags": tags})) == {"tags"}
    assert validate_project_create({"name": "p", "tags": tags[:20]}).tags


def test_info_の件数と値の検証() -> None:
    info = {f"k{i}": "v" for i in range(51)}
    assert fields(invalid(validate_project_create, {"name": "p", "info": info})) == {"info"}
    error = invalid(validate_project_create, {"name": "p", "info": {"a/b": "v", "k": "", "j": 1}})
    assert fields(error) == {"info.a/b", "info.k", "info.j"}
    error = invalid(validate_event_create, {"name": "e", "info": {"会場・アクセス": "v"}})
    assert fields(error) == {"info.会場・アクセス"}


@pytest.mark.parametrize("validate", [validate_project_create, validate_event_create])
def test_作成時の_info_の_key_に_ドット_だけの_key_は_400(validate: Any) -> None:
    """``.`` と ``..`` の key は、パスの正規化で親の Project や Event の操作として届くので拒む。"""
    error = invalid(validate, {"name": "n", "info": {".": "v", "..": "v", "a.b": "v"}})
    assert fields(error) == {"info..", "info...", "info.a.b"}
    assert all("「.」" in item.reason for item in error.error.errors)


def test_project_更新は渡した項目だけを持つ() -> None:
    assert validate_project_update({}).name is None
    request = validate_project_update({"tags": []})
    assert (request.name, request.tags) == (None, ())
    assert fields(invalid(validate_project_update, {"name": None})) == {"name"}
    assert fields(invalid(validate_project_update, {"tags": None})) == {"tags"}
    assert fields(invalid(validate_project_update, {"info": {}})) == {"info"}


def test_本文がオブジェクトでなければ_400() -> None:
    assert fields(invalid(validate_project_create, [])) == {"body"}


# ---- Event ----


def test_event_作成は_name_だけでよい() -> None:
    request = validate_event_create({"name": "前夜祭"})
    assert (request.starts_at, request.ends_at) == (None, None)


def test_event_作成の日時はオフセットを保つ() -> None:
    request = validate_event_create(
        {"name": "e", "starts_at": "2026-05-10T09:00:00+09:00", "ends_at": "2026-05-10T11:00:00Z"}
    )
    assert request.starts_at is not None
    assert request.starts_at.utcoffset().total_seconds() == 9 * 3600  # type: ignore[union-attr]
    assert request.ends_at == datetime(2026, 5, 10, 11, tzinfo=UTC)


@pytest.mark.parametrize(
    ("body", "bad"),
    [
        ({"starts_at": "2026-05-10T09:00:00"}, "starts_at"),
        ({"ends_at": "2026-05-10"}, "ends_at"),
        ({"starts_at": 1}, "starts_at"),
        (
            {"starts_at": "2026-05-10T09:00:00Z", "ends_at": "2026-05-10T08:59:59Z"},
            "ends_at",
        ),
    ],
)
def test_event_作成の日時が不正なら_400(body: dict[str, Any], bad: str) -> None:
    assert fields(invalid(validate_event_create, {"name": "e", **body})) == {bad}


def test_event_更新は渡した項目だけを持ち_null_で日時を消せる() -> None:
    request = validate_event_update({"starts_at": None, "name": "x"})
    assert request.changes == {"name": "x", "starts_at": None}
    assert validate_event_update({}).changes == {}
    assert fields(invalid(validate_event_update, {"name": None})) == {"name"}
    assert fields(invalid(validate_event_update, {"info": {}})) == {"info"}


def test_event_更新で両方を渡したときは前後を検査する() -> None:
    body = {"starts_at": "2026-05-10T09:00:00Z", "ends_at": "2026-05-09T09:00:00Z"}
    assert fields(invalid(validate_event_update, body)) == {"ends_at"}


# ---- Info の登録、Document ----


def test_info_put() -> None:
    assert validate_info_put({"value": "公園"}) == "公園"
    assert fields(invalid(validate_info_put, {})) == {"value"}
    assert fields(invalid(validate_info_put, {"value": ""})) == {"value"}
    assert fields(invalid(validate_info_put, {"value": "a" * 2001})) == {"value"}
    assert validate_info_put({"value": "a" * 2000})
    assert fields(invalid(validate_info_put, {"value": 1})) == {"value"}
    assert fields(invalid(validate_info_put, {"value": "v", "x": 1})) == {"x"}


def test_document_作成() -> None:
    request = validate_document_create({"title": "説明", "body": "本文"})
    assert (request.title, request.body) == ("説明", "本文")
    assert fields(invalid(validate_document_create, {})) == {"title", "body"}
    assert fields(invalid(validate_document_create, {"title": "a" * 201, "body": "b"})) == {"title"}
    assert fields(invalid(validate_document_create, {"title": "t", "body": "b" * 10_001})) == {
        "body"
    }
    assert validate_document_create({"title": "t" * 200, "body": "b" * 10_000})


def test_document_更新は渡した項目だけを持つ() -> None:
    request = validate_document_update({"body": "新"})
    assert (request.title, request.body) == (None, "新")
    assert fields(invalid(validate_document_update, {"title": None})) == {"title"}
    assert fields(invalid(validate_document_update, {"body": ""})) == {"body"}
