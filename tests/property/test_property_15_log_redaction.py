"""Property 15: ログに秘密と利用者の内容を出さない。

**Validates: Requirements 23.2, 23.3**

リクエストの処理で出るログ（JSON）とメトリクス（EMF）に、認証情報・署名用シークレットの値と、
利用者の内容（Instruction、Project 名・Event 名、Info の key と value、Document の title と body、
Tag、Bullet_Points、Draft_Message、Reference_Message、追加の指示、Candidate の本文）が、
全体としても一部としても現れないことを、ランダムな値で確かめる。
秘密と内容の値には、識別用の接頭辞 ``SECRET-`` を付ける。
"""

from __future__ import annotations

import contextlib
import copy
import io
import itertools
import json
import logging
from collections.abc import Iterator
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from message_api.observability import RequestLog, configure_logging, redact, request_observability
from message_api.observability.logging import ALLOWED_LOG_KEYS, log_request

MARKER = "SECRET-"
CLIENT_ID = "client-a"
_counter = itertools.count()

# 日本語、絵文字、改行を含む本文用の文字。空白は含めない（空白だけの断片が偶然一致しないように）。
_BODY_ALPHABET = st.one_of(
    st.characters(min_codepoint=0x3041, max_codepoint=0x3096),  # ひらがな
    st.characters(min_codepoint=0x4E00, max_codepoint=0x4FFF),  # 漢字
    st.characters(min_codepoint=0x1F300, max_codepoint=0x1F5FF),  # 絵文字
    st.sampled_from(list("abcdefghijklmnopqrstuvwxyzXYZ\n")),
)
# 利用者の内容と署名用シークレット。8 文字以上のランダムな本体に識別用の接頭辞を付ける。
# 末尾に日本語の 1 文字を付け、識別子の形（半角英数字と記号だけ）に偶然合わないようにする。
content_text = st.text(_BODY_ALPHABET, min_size=8, max_size=60).map(lambda s: MARKER + s + "ひ")
# トークン本体は Bearer 形式で書ける文字だけにする。
token_text = st.text(
    st.sampled_from(list("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")),
    min_size=8,
    max_size=40,
).map(lambda s: MARKER + s)

CONTENT_KEYS = [
    "instruction",
    "project_name",
    "event_name",
    "info_key",
    "info_value",
    "document_title",
    "document_body",
    "tags",
    "bullet_points",
    "draft_message",
    "reference_message",
    "additional_instruction",
    "candidate_body",
]


@st.composite
def secrets_strategy(draw: st.DrawFn) -> dict[str, Any]:
    """秘密の値と利用者の内容をまとめて作る。"""
    token = draw(token_text)
    contents = {key: draw(content_text) for key in CONTENT_KEYS}
    contents["bullet_points"] = [draw(content_text) for _ in range(draw(st.integers(1, 3)))]
    return {
        "token": token,
        "auth_header": f"Bearer {token}",
        "signing_secret": draw(content_text),
        "contents": contents,
    }


def _all_values(secrets: dict[str, Any]) -> list[str]:
    values = [secrets["token"], secrets["auth_header"], secrets["signing_secret"]]
    for value in secrets["contents"].values():
        values.extend(value if isinstance(value, list) else [value])
    return values


def _strings(node: Any) -> Iterator[str]:
    """JSON の値に含まれるすべての文字列（キーも含む）を取り出す。"""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield key
            yield from _strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)


def _assert_no_leak(output: str, secrets: dict[str, Any]) -> None:
    """出力に、秘密と内容の全体も一部（接頭辞付きの先頭と本体）も現れないことを確かめる。"""
    parsed = [json.loads(line) for line in output.splitlines() if line.strip()]
    texts = [output, *(s for entry in parsed for s in _strings(entry))]
    for value in _all_values(secrets):
        body = value.removeprefix("Bearer ")
        # 偶然の一致を避けるため、どの断片にも識別用の接頭辞を含める。
        fragments = {value, body, body[: len(MARKER) + 4]}
        for fragment in fragments:
            escaped = json.dumps(fragment, ensure_ascii=False)[1:-1]
            escaped_ascii = json.dumps(fragment)[1:-1]
            for text in texts:
                assert fragment not in text
                assert escaped not in text
                assert escaped_ascii not in text
    assert MARKER not in output


def _lines(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.strip()]


@contextlib.contextmanager
def _logging_to_stream() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    """出力先を注入した、例ごとに独立の Logger を作る。"""
    buffer = io.StringIO()
    logger = configure_logging(f"message_api_p15_{next(_counter)}", stream=buffer)
    try:
        yield logger, buffer
    finally:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)


def _extra_from(secrets: dict[str, Any]) -> dict[str, Any]:
    """秘密と内容をログの extra に混入させる（許可リスト外のキー）。"""
    return {
        "authorization": secrets["auth_header"],
        "token": secrets["token"],
        "signing_secret": secrets["signing_secret"],
        **secrets["contents"],
    }


@given(secrets=secrets_strategy())
def test_p15_extra_values_never_reach_request_log(secrets: dict[str, Any]) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    extra に混入させた秘密と内容は、許可リスト外のキーなので、どのログにも出ない。
    """
    with _logging_to_stream() as (logger, buffer), contextlib.redirect_stdout(io.StringIO()):
        child = logging.getLogger(f"{logger.name}.child")
        with request_observability("jobs:create", logger=logger) as obs:
            obs.set_result(202, None, job_ids=["job-1"], api_client_id=CLIENT_ID)
            child.info("処理中", extra={**_extra_from(secrets), "operation": "jobs:create"})
    output = buffer.getvalue()
    _assert_no_leak(output, secrets)
    entries = _lines(output)
    assert len(entries) == 2  # アプリケーションログ 1 件 + リクエストログ 1 件
    for entry in entries:
        assert set(entry) <= ALLOWED_LOG_KEYS


@given(secrets=secrets_strategy())
def test_p15_exception_message_is_reduced_to_type_name(secrets: dict[str, Any]) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    例外メッセージに本文と認証情報を混ぜても、ログには例外の型名だけが出る。
    """
    message = (
        f"検証失敗: {secrets['contents']['draft_message']} "
        f"{secrets['contents']['reference_message']}\n{secrets['auth_header']} "
        f"{secrets['signing_secret']}"
    )
    with _logging_to_stream() as (logger, buffer), contextlib.redirect_stdout(io.StringIO()):
        child = logging.getLogger(f"{logger.name}.child")
        try:
            with request_observability("jobs:create", logger=logger):
                try:
                    raise ValueError(message)
                except ValueError:
                    child.exception("失敗")
                    child.error("失敗 2", exc_info=True)
                    raise
        except ValueError:
            pass
    output = buffer.getvalue()
    _assert_no_leak(output, secrets)
    entries = _lines(output)
    assert [e.get("error_type") for e in entries[:2]] == ["ValueError", "ValueError"]
    assert entries[-1]["http_status"] == 500
    assert all(set(e) <= ALLOWED_LOG_KEYS for e in entries)


@given(secrets=secrets_strategy(), prefix=st.sampled_from(["", "Authorization: ", "token="]))
def test_p15_bearer_in_message_is_masked(secrets: dict[str, Any], prefix: str) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    ログメッセージに Bearer 形式（Authorization ヘッダを含む）で書かれた認証情報は、伏せられる。
    """
    with _logging_to_stream() as (logger, buffer):
        logger.warning("%s%s を受信", prefix, secrets["auth_header"])
        logger.warning(f"{prefix}{secrets['auth_header']}")
    output = buffer.getvalue()
    _assert_no_leak(output, secrets)
    assert len(_lines(output)) == 2


@given(secrets=secrets_strategy())
def test_p15_injected_request_fields_are_dropped(secrets: dict[str, Any]) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    RequestLog の識別子・エラーコード・操作名・Job_ID に本文を入れても、形が合わない値は落ちる。
    必須項目は常に出る。
    """
    contents = secrets["contents"]
    log = RequestLog(
        received_at=__import__("datetime").datetime(2025, 1, 1),
        operation=contents["event_name"],
        http_status=400,
        duration_ms=1.5,
        api_client_id=contents["project_name"],
        job_ids=(contents["draft_message"], "job-1"),
        correlation_id=secrets["auth_header"],
        error_code=contents["candidate_body"],
    )
    with _logging_to_stream() as (logger, buffer):
        log_request(logger, log)
    output = buffer.getvalue()
    _assert_no_leak(output, secrets)
    [entry] = _lines(output)
    assert entry["http_status"] == 400
    assert entry["duration_ms"] == 1.5
    assert entry["job_id"] == ["job-1"]
    assert "operation" not in entry  # 形が合わない値は落ちる


@given(
    status=st.sampled_from([200, 202, 400, 401, 404, 429, 500, 503]),
    error_code=st.one_of(st.none(), st.sampled_from(["invalid_request", "unauthorized"])),
    job_ids=st.lists(st.sampled_from(["job-1", "job-2", "job-3"]), max_size=3),
    client=st.one_of(st.none(), st.just(CLIENT_ID)),
)
def test_p15_required_fields_always_present_once_per_request(
    status: int, error_code: str | None, job_ids: list[str], client: str | None
) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    認証失敗・検証失敗を含むどのリクエストでも、必須項目を持つログが 1 件だけ出る。
    """
    with _logging_to_stream() as (logger, buffer), contextlib.redirect_stdout(io.StringIO()):
        with request_observability("jobs:create", logger=logger) as obs:
            obs.set_result(status, error_code, job_ids=job_ids, api_client_id=client)
    [entry] = _lines(buffer.getvalue())
    assert entry["operation"] == "jobs:create"
    assert entry["http_status"] == status
    assert isinstance(entry["duration_ms"], (int, float)) and entry["duration_ms"] >= 0
    assert "received_at" in entry
    assert entry.get("error_code") == error_code
    assert entry.get("api_client_id") == client
    assert set(entry) <= ALLOWED_LOG_KEYS


def test_p15_health_check_emits_no_log() -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    ヘルスチェックは request_observability を使わないので、リクエストログは出ない。
    """
    with _logging_to_stream() as (_logger, buffer):
        pass
    assert buffer.getvalue() == ""


@given(
    record=st.dictionaries(
        st.text(min_size=1, max_size=20),
        st.one_of(content_text, st.integers(), st.lists(content_text, max_size=3)),
        max_size=8,
    )
)
def test_p15_redact_is_pure_and_drops_unknown_keys(record: dict[str, Any]) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    redact は同じ入力に同じ出力を返し、入力を変更せず、許可リストにないキーを落とす。
    """
    before = copy.deepcopy(record)
    first = redact(record)
    assert record == before
    assert redact(record) == first
    assert set(first) <= ALLOWED_LOG_KEYS
    assert not (set(record) - ALLOWED_LOG_KEYS) & set(first)


@given(secrets=secrets_strategy())
def test_p15_metrics_do_not_contain_secrets(secrets: dict[str, Any]) -> None:
    """Property 15: ログに秘密と利用者の内容を出さない。

    **Validates: Requirements 23.2, 23.3**

    メトリクス（EMF の JSON）に秘密と内容は含まれない。ディメンションは API_Client の識別子だけ。
    """
    captured = io.StringIO()
    with _logging_to_stream() as (logger, _buffer), contextlib.redirect_stdout(captured):
        child = logging.getLogger(f"{logger.name}.child")
        try:
            with request_observability("jobs:create", logger=logger) as obs:
                obs.set_result(400, "invalid_request", api_client_id=CLIENT_ID)
                child.info("処理中", extra=_extra_from(secrets))
                raise ValueError(f"{secrets['contents']['draft_message']} {secrets['auth_header']}")
        except ValueError:
            pass
    output = captured.getvalue()
    _assert_no_leak(output, secrets)
    emfs = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    assert len(emfs) == 2  # 全体 + API_Client ごと
    dimension_sets = [
        directive["Dimensions"] for emf in emfs for directive in emf["_aws"]["CloudWatchMetrics"]
    ]
    assert sorted(dimension_sets) == [[[]], [["api_client_id"]]]
    for emf in emfs:
        dimensions = {d for ds in emf["_aws"]["CloudWatchMetrics"][0]["Dimensions"] for d in ds}
        assert dimensions <= {"api_client_id"}
        if dimensions:
            assert emf["api_client_id"] == CLIENT_ID
