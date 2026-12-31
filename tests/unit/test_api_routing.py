"""ルーティングと例外ハンドラの単体テスト（要件 14.1、14.2、14.7、17.5）。

API Gateway のイベントの辞書を作り、Powertools のリゾルバーを直接呼ぶ。
"""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from message_api.api.app import MAX_BODY_BYTES, create_app, error_response_body
from message_api.api.dispatcher import (
    ApiResponse,
    CallerContext,
    UnconnectedDispatcher,
)
from message_api.api.validation import (
    GenerationRequest,
    RegenerationRequest,
    ValidationContext,
)
from message_api.api.validation_resources import INFO_KEY_SYMBOLS
from message_api.app.ports import ConcurrentUpdateError, StorageUnavailableError
from message_api.domain.api_client import ROUTES
from message_api.domain.enums import ErrorCode, GenerationMode
from message_api.domain.errors import ApiError, build_error

# オーソライザーが context に入れる値（操作ごとの許可はない）
AUTHORIZER = {"api_client_id": "client-1"}


class FakeDispatcher:
    """呼び出しを記録し、決まった応答を返す Dispatcher。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.raise_error: ApiError | None = None

    def _record(self, name: str, *args: Any) -> ApiResponse:
        self.calls.append((name, args))
        if self.raise_error is not None:
            raise self.raise_error
        return ApiResponse(status=200, body={"op": name})

    def validation_context(self, caller: CallerContext) -> ValidationContext:
        return ValidationContext.of(["X", "Instagram", "Facebook"])

    def health(self) -> ApiResponse:
        return self._record("health")

    def list_platforms(self, caller: CallerContext) -> ApiResponse:
        return self._record("list_platforms", caller)

    def list_style_presets(self, caller: CallerContext) -> ApiResponse:
        return self._record("list_style_presets", caller)

    def create_generation_job(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        idempotency_key: str | None,
        request: GenerationRequest,
    ) -> ApiResponse:
        self.calls.append(
            ("create_generation_job", (caller, owner_id, project_id, idempotency_key, request))
        )
        return ApiResponse(status=202, body={"job_id": "j1"}, headers={"X-Test": "1"})

    def get_generation_job(
        self, caller: CallerContext, owner_id: str, project_id: str, job_id: str
    ) -> ApiResponse:
        return self._record("get_generation_job", caller, owner_id, project_id, job_id)

    def create_regeneration(
        self,
        caller: CallerContext,
        owner_id: str,
        project_id: str,
        job_id: str,
        idempotency_key: str | None,
        request: RegenerationRequest,
    ) -> ApiResponse:
        return self._record(
            "create_regeneration", caller, owner_id, project_id, job_id, idempotency_key, request
        )

    def search_candidates(
        self, caller: CallerContext, owner_id: str, project_id: str, query: Mapping[str, Any]
    ) -> ApiResponse:
        return self._record("search_candidates", caller, owner_id, project_id, dict(query))

    def get_candidate(
        self, caller: CallerContext, owner_id: str, project_id: str, candidate_id: str
    ) -> ApiResponse:
        return self._record("get_candidate", caller, owner_id, project_id, candidate_id)

    def delete_owner(
        self, caller: CallerContext, owner_id: str, *, remaining_time_ms: Any = None
    ) -> ApiResponse:
        self.remaining_time_ms = remaining_time_ms
        return self._record("delete_owner", caller, owner_id)

    def __getattr__(self, name: str) -> Any:
        """リソースの操作（引数の形は問わない）を、呼び出しの記録だけで受ける。"""
        if name.startswith("_"):
            raise AttributeError(name)

        def record(*args: Any) -> ApiResponse:
            return self._record(name, *args)

        return record


def make_event(
    method: str,
    path: str,
    *,
    body: Any = None,
    raw_body: str | None = None,
    query: dict[str, str] | None = None,
    authorizer: dict[str, Any] | None = AUTHORIZER,
    base64_body: bool = False,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """API Gateway（REST）のプロキシ統合のイベントを作る。"""
    text = raw_body if raw_body is not None else (None if body is None else json.dumps(body))
    request_context: dict[str, Any] = {"httpMethod": method, "path": path, "stage": "prod"}
    if authorizer is not None:
        request_context["authorizer"] = authorizer
    return {
        "resource": path,
        "path": path,
        "httpMethod": method,
        "headers": {"Content-Type": "application/json", **(headers or {})},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "requestContext": request_context,
        "body": text,
        "isBase64Encoded": base64_body,
    }


def call(app: Any, event: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, Any]]:
    """リゾルバーを呼び、(ステータス, 本文, ヘッダ) を返す。"""
    result = app.resolve(event, None)
    return result["statusCode"], json.loads(result["body"]), result["multiValueHeaders"]


GEN_PATH = "/v1/projects/prj_1/generation-jobs"
OWNER_QUERY = {"owner_id": "o1"}


def valid_generation_body() -> dict[str, Any]:
    return {"instruction": "勉強会を告知する", "platform": "X"}


def gen_event(path: str = GEN_PATH, **kwargs: Any) -> dict[str, Any]:
    """生成系の POST のイベント（owner_id のクエリつき）。"""
    kwargs.setdefault("query", OWNER_QUERY)
    return make_event("POST", path, **kwargs)


@pytest.fixture
def dispatcher() -> FakeDispatcher:
    return FakeDispatcher()


@pytest.fixture
def app(dispatcher: FakeDispatcher) -> Any:
    return create_app(dispatcher)


# ---- ルーティング ----


@pytest.mark.parametrize(
    ("method", "path", "operation", "args"),
    [
        ("GET", "/v1/platforms", "list_platforms", 1),
        ("GET", "/v1/style-presets", "list_style_presets", 1),
        ("DELETE", "/v1/owners/owner-1", "delete_owner", 2),
    ],
)
def test_simple_routes_reach_dispatcher(
    app: Any, dispatcher: FakeDispatcher, method: str, path: str, operation: str, args: int
) -> None:
    status, body, _ = call(app, make_event(method, path))
    assert (status, body) == (200, {"op": operation})
    name, params = dispatcher.calls[-1]
    assert name == operation
    assert len(params) == args
    assert params[0] == CallerContext("client-1")
    if args == 2:
        assert params[1] == path.rsplit("/", 1)[1]


def test_health_needs_no_authorizer(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", "/health", authorizer=None))
    assert (status, body) == (200, {"op": "health"})


def test_generation_scoped_get_routes_reach_dispatcher(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    call(app, make_event("GET", GEN_PATH + "/job-1", query=OWNER_QUERY))
    name, (_, owner, project, job) = dispatcher.calls[-1]
    assert (name, owner, project, job) == ("get_generation_job", "o1", "prj_1", "job-1")
    call(app, make_event("GET", "/v1/projects/prj_1/candidates/cand-1", query=OWNER_QUERY))
    name, (_, owner, project, cand) = dispatcher.calls[-1]
    assert (name, owner, project, cand) == ("get_candidate", "o1", "prj_1", "cand-1")


def test_search_candidates_passes_query(app: Any, dispatcher: FakeDispatcher) -> None:
    query = {"owner_id": "o1", "limit": "5"}
    status, _, _ = call(app, make_event("GET", "/v1/projects/prj_1/candidates", query=query))
    assert status == 200
    name, (_, owner, project, passed) = dispatcher.calls[-1]
    assert (name, owner, project) == ("search_candidates", "o1", "prj_1")
    assert passed["limit"] == ["5"]


def test_create_generation_job_validates_and_passes_typed_request(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    status, body, headers = call(
        app,
        gen_event(GEN_PATH, body=valid_generation_body(), headers={"Idempotency-Key": "k-1"}),
    )
    assert status == 202
    assert body == {"job_id": "j1"}
    assert headers["X-Test"] == ["1"]
    caller, owner, project, key, request = dispatcher.calls[-1][1]
    assert caller.api_client_id == "client-1"
    assert (owner, project, key) == ("o1", "prj_1", "k-1")
    assert request.generation_mode is GenerationMode.GENERATE
    assert request.candidate_count == 3


def test_idempotency_key_header_is_optional_and_checked(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    call(app, gen_event(GEN_PATH, body=valid_generation_body()))
    assert dispatcher.calls[-1][1][3] is None
    lower = gen_event(GEN_PATH, body=valid_generation_body(), headers={"idempotency-key": "k"})
    call(app, lower)
    assert dispatcher.calls[-1][1][3] == "k"
    count = len(dispatcher.calls)
    for bad in ("", "k" * 256):
        status, body, _ = call(
            app,
            gen_event(GEN_PATH, body=valid_generation_body(), headers={"Idempotency-Key": bad}),
        )
        assert (status, body["errors"][0]["field"]) == (400, "Idempotency-Key")
    assert len(dispatcher.calls) == count


def test_owner_id_query_is_required_for_generation_routes(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    status, body, _ = call(app, make_event("POST", GEN_PATH, body=valid_generation_body()))
    assert (status, body["errors"][0]["field"]) == (400, "owner_id")
    assert dispatcher.calls == []


def test_create_regeneration_routes_with_job_id(app: Any, dispatcher: FakeDispatcher) -> None:
    status, _, _ = call(
        app, gen_event(GEN_PATH + "/job-9/regenerations", body={"instruction": "短く"})
    )
    assert status == 200
    name, (_, owner, project, job_id, key, request) = dispatcher.calls[-1]
    assert (name, owner, project, job_id, key) == (
        "create_regeneration",
        "o1",
        "prj_1",
        "job-9",
        None,
    )
    assert request.instruction == "短く"
    call(app, gen_event(GEN_PATH + "/job-9/regenerations", body={}))
    assert dispatcher.calls[-1][1][-1].instruction is None


def test_unknown_path_returns_common_error_format(app: Any) -> None:
    status, body, _ = call(app, make_event("GET", "/v2/platforms"))
    assert status == 404
    assert body["error_code"] == "not_found"
    assert body["retryable"] is False


def test_path_id_length_is_checked(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", GEN_PATH + "/" + "a" * 129, query=OWNER_QUERY))
    assert (status, body["error_code"]) == (404, "not_found")
    assert dispatcher.calls == []


def test_missing_authorizer_context_is_401(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/platforms", authorizer=None))
    assert (status, body["error_code"], body["retryable"]) == (401, "unauthorized", False)
    assert dispatcher.calls == []


def test_操作ごとの許可はなく_認証済みならどの操作もユースケースに届く(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    """context に旧版の ``allowed_operations`` が残っていても、見ずに呼び出し元だけを渡す。"""
    old_context = {"api_client_id": "client-b", "allowed_operations": "projects:read"}
    for path, name in (
        ("/v1/projects/prj_1/info/k", "get_info"),
        ("/v1/projects/prj_1/events/evt_1/documents", "list_documents"),
    ):
        status, _, _ = call(app, make_event("GET", path, query=OWNER_QUERY, authorizer=old_context))
        assert status == 200
        called, params = dispatcher.calls[-1]
        assert called == name
        assert params[0] == CallerContext("client-b")


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (StorageUnavailableError("throttled"), 503, "service_unavailable"),
        (ConcurrentUpdateError("conflict"), 409, "concurrent_update"),
    ],
)
def test_ユースケースが変換しなかった_repository_の例外も共通の形にする(
    app: Any, dispatcher: FakeDispatcher, error: Exception, status: int, code: str
) -> None:
    def fail(*args: Any) -> ApiResponse:
        raise error

    dispatcher.delete_project = fail  # type: ignore[attr-defined]
    got, body, _ = call(app, make_event("DELETE", "/v1/projects/prj_1", query=OWNER_QUERY))
    assert (got, body["error_code"], body["retryable"]) == (status, code, True)


def test_owner_の削除に_lambda_の残り時間を渡す(app: Any, dispatcher: FakeDispatcher) -> None:
    class Context:
        def get_remaining_time_in_millis(self) -> int:
            return 12_345

    result = app.resolve(make_event("DELETE", "/v1/owners/owner-1"), Context())
    assert result["statusCode"] == 200
    assert dispatcher.remaining_time_ms() == 12_345
    call(app, make_event("DELETE", "/v1/owners/owner-1"))
    assert dispatcher.remaining_time_ms is None


# ---- 共通のエラー形式 ----


def test_validation_error_response_shape(app: Any, dispatcher: FakeDispatcher) -> None:
    payload = {"platform": "Mastodon", "candidate_count": 0, "delivery_mode": "callback"}
    status, body, _ = call(app, gen_event(GEN_PATH, body=payload))
    assert status == 400
    assert body["error_code"] == "invalid_request"
    assert body["retryable"] is False
    assert body["job_id"] is None  # Generation_Job を作らない（要件 14.3）
    by_field = {e["field"]: e for e in body["errors"]}
    assert set(by_field) == {"instruction", "platform", "candidate_count", "delivery_mode"}
    assert "error_code" not in by_field["instruction"]
    assert by_field["platform"]["error_code"] == "unsupported_value"
    assert by_field["platform"]["supported_values"] == ["X", "Instagram", "Facebook"]
    assert not [c for c in dispatcher.calls if c[0] == "create_generation_job"]


def test_unsupported_platform_alone_is_400_with_its_code(app: Any) -> None:
    payload = {**valid_generation_body(), "platform": "Mastodon"}
    status, body, _ = call(app, gen_event(GEN_PATH, body=payload))
    assert (status, body["error_code"]) == (400, "unsupported_value")


def test_api_error_from_dispatcher_is_converted(app: Any, dispatcher: FakeDispatcher) -> None:
    dispatcher.raise_error = ApiError(
        build_error(ErrorCode.NOT_FOUND, "見つかりません"),
    )
    status, body, _ = call(app, make_event("GET", GEN_PATH + "/j1", query=OWNER_QUERY))
    assert status == 404
    assert body == {
        "error_code": "not_found",
        "message": "見つかりません",
        "retryable": False,
        "job_id": None,
        "errors": [],
    }


def test_error_response_includes_job_id_retry_after_and_quota_reset() -> None:
    err = ApiError(
        build_error(ErrorCode.RATE_LIMIT_EXCEEDED, "流量超過", job_id="j1"),
        retry_after=3,
        quota_reset_at=datetime(2025, 1, 2, tzinfo=UTC),
    )
    body = error_response_body(err)
    assert body["job_id"] == "j1"
    assert body["retryable"] is True
    assert body["quota_reset_at"] == "2025-01-02T00:00:00+00:00"


def test_retry_after_header(app: Any, dispatcher: FakeDispatcher) -> None:
    dispatcher.raise_error = ApiError(
        build_error(ErrorCode.RATE_LIMIT_EXCEEDED, "x"), retry_after=2
    )
    status, body, headers = call(app, make_event("GET", "/v1/platforms"))
    assert (status, body["retryable"]) == (429, True)
    assert headers["Retry-After"] == ["2"]


def test_unknown_route_is_404_in_common_format(app: Any) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/unknown"))
    assert status == 404
    assert set(body) == {"error_code", "message", "retryable", "job_id", "errors"}
    assert (body["error_code"], body["retryable"]) == ("not_found", False)


def test_unexpected_exception_is_500_without_detail(
    app: Any, dispatcher: FakeDispatcher, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(caller: CallerContext) -> ApiResponse:
        raise RuntimeError("secret-detail")

    dispatcher.list_platforms = boom  # type: ignore[method-assign]
    with caplog.at_level("ERROR"):
        status, body, _ = call(app, make_event("GET", "/v1/platforms"))
    assert status == 500
    assert (body["error_code"], body["retryable"], body["job_id"]) == (
        "internal_error",
        False,
        None,
    )
    assert body["errors"] == []
    assert "secret-detail" not in json.dumps(body)
    assert "secret-detail" in caplog.text


def test_unconnected_response_uses_common_format() -> None:
    app = create_app(UnconnectedDispatcher())
    status, body, _ = call(app, make_event("GET", "/health", authorizer=None))
    assert status == 501
    assert body["error_code"] == "internal_error"
    assert {"retryable", "job_id", "errors"} <= set(body)


# ---- 本文の大きさと JSON ----


def test_body_over_256kb_is_413(app: Any, dispatcher: FakeDispatcher) -> None:
    filler = "a" * (MAX_BODY_BYTES)  # JSON の枠を足すと上限を超える
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=json.dumps({"x": filler})))
    assert status == 413
    assert body["error_code"] == "request_too_large"
    assert body["retryable"] is False
    assert dispatcher.calls == []


def test_body_size_boundary_is_in_bytes(app: Any) -> None:
    # ちょうど上限のバイト数: 大きさの検査は通り、検証で invalid_request になる
    pad = MAX_BODY_BYTES - len(json.dumps({"x": ""}))
    at_limit = json.dumps({"x": "a" * pad})
    assert len(at_limit.encode()) == MAX_BODY_BYTES
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=at_limit))
    assert (status, body["error_code"]) == (400, "invalid_request")
    # 1 バイト超える
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=at_limit[:-2] + 'a"}'))
    assert status == 413
    # 文字数は上限以下でも、UTF-8 のバイト数が上限を超えれば 413
    multibyte = json.dumps({"x": "あ" * (MAX_BODY_BYTES // 3)}, ensure_ascii=False)
    assert len(multibyte) < MAX_BODY_BYTES < len(multibyte.encode())
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=multibyte))
    assert (status, body["error_code"]) == (413, "request_too_large")


def test_base64_body_is_decoded_and_measured(app: Any, dispatcher: FakeDispatcher) -> None:
    raw = base64.b64encode(json.dumps(valid_generation_body()).encode()).decode()
    status, _, _ = call(app, gen_event(GEN_PATH, raw_body=raw, base64_body=True))
    assert status == 202
    big = base64.b64encode(b'{"x":"' + b"a" * MAX_BODY_BYTES + b'"}').decode()
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=big, base64_body=True))
    assert (status, body["error_code"]) == (413, "request_too_large")


@pytest.mark.parametrize("raw", ["{not json", "", "NaN", '{"a": Infinity}'])
def test_unparsable_body_is_invalid_request(app: Any, dispatcher: FakeDispatcher, raw: str) -> None:
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body=raw))
    assert status == 400
    assert body["error_code"] == "invalid_request"
    assert body["errors"][0]["field"] == "body"
    assert dispatcher.calls == []


def test_missing_body_and_non_object_body(app: Any) -> None:
    status, body, _ = call(app, gen_event(GEN_PATH))
    assert (status, body["error_code"]) == (400, "invalid_request")
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body="[1]"))
    assert (status, body["error_code"]) == (400, "invalid_request")


def test_regeneration_body_checks(app: Any) -> None:
    path = GEN_PATH + "/j1/regenerations"
    status, body, _ = call(app, gen_event(path, raw_body="{"))
    assert (status, body["error_code"]) == (400, "invalid_request")
    status, body, _ = call(app, gen_event(path, body={"additional_instruction": "短く"}))
    assert status == 400
    assert {e["field"] for e in body["errors"]} == {"additional_instruction"}


# ---- 未接続 ----


def test_unconnected_dispatcher_returns_501() -> None:
    app = create_app(UnconnectedDispatcher())
    status, body, _ = call(app, make_event("GET", "/v1/platforms"))
    assert status == 501
    assert body["retryable"] is False
    status, _, _ = call(app, make_event("GET", "/health", authorizer=None))
    assert status == 501
    # 本文の大きさと JSON の検査は、未接続でも先に働く
    status, body, _ = call(app, gen_event(GEN_PATH, raw_body="{"))
    assert (status, body["error_code"]) == (400, "invalid_request")
    # 検証に進むと設定データが要るので 501
    status, _, _ = call(app, gen_event(GEN_PATH, body=valid_generation_body()))
    assert status == 501


# ---- リソース（Project・Event・Info・Document・Tag 検索）----

OWNER = {"owner_id": "o1"}
PROJECT = "/v1/projects/prj_1"
EVENT = PROJECT + "/events/evt_1"


@pytest.mark.parametrize(
    ("method", "path", "operation", "body"),
    [
        ("POST", "/v1/projects", "create_project", {"name": "p"}),
        ("GET", "/v1/projects", "list_projects", None),
        ("GET", PROJECT, "get_project", None),
        ("PATCH", PROJECT, "update_project", {"name": "q"}),
        ("DELETE", PROJECT, "delete_project", None),
        ("POST", PROJECT + "/events", "create_event", {"name": "e"}),
        ("GET", PROJECT + "/events", "list_events", None),
        ("GET", EVENT, "get_event", None),
        ("PATCH", EVENT, "update_event", {"name": "f"}),
        ("DELETE", EVENT, "delete_event", None),
        ("GET", PROJECT + "/info", "list_info", None),
        ("GET", PROJECT + "/info/k", "get_info", None),
        ("PUT", PROJECT + "/info/k", "put_info", {"value": "v"}),
        ("DELETE", PROJECT + "/info/k", "delete_info", None),
        ("GET", EVENT + "/info", "list_info", None),
        ("GET", EVENT + "/info/k", "get_info", None),
        ("PUT", EVENT + "/info/k", "put_info", {"value": "v"}),
        ("DELETE", EVENT + "/info/k", "delete_info", None),
        ("POST", PROJECT + "/documents", "create_document", {"title": "t", "body": "b"}),
        ("GET", PROJECT + "/documents", "list_documents", None),
        ("GET", PROJECT + "/documents/doc_1", "get_document", None),
        ("PATCH", PROJECT + "/documents/doc_1", "update_document", {"title": "t"}),
        ("DELETE", PROJECT + "/documents/doc_1", "delete_document", None),
        ("POST", EVENT + "/documents", "create_document", {"title": "t", "body": "b"}),
        ("GET", EVENT + "/documents", "list_documents", None),
        ("GET", EVENT + "/documents/doc_1", "get_document", None),
        ("PATCH", EVENT + "/documents/doc_1", "update_document", {"body": "b"}),
        ("DELETE", EVENT + "/documents/doc_1", "delete_document", None),
    ],
)
def test_リソースのルートは_dispatcher_に届く(
    app: Any,
    dispatcher: FakeDispatcher,
    method: str,
    path: str,
    operation: str,
    body: dict[str, Any] | None,
) -> None:
    status, response, _ = call(app, make_event(method, path, body=body, query=OWNER))
    assert (status, response) == (200, {"op": operation})
    name, params = dispatcher.calls[-1]
    assert name == operation
    assert params[0].api_client_id == "client-1"
    assert params[1] == "o1"


def test_tag_検索のルート(app: Any, dispatcher: FakeDispatcher) -> None:
    event = make_event("GET", "/v1/events", query=OWNER)
    event["multiValueQueryStringParameters"] = {"owner_id": ["o1"], "tag": ["b", "#A"]}
    status, _, _ = call(app, event)
    assert status == 200
    name, (_, owner_id, query) = dispatcher.calls[-1]
    assert (name, owner_id, query.tags) == ("search_events", "o1", ("a", "b"))


def test_tag_検索は_tag_がなければ_400(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/events", query=OWNER))
    assert (status, body["error_code"], body["errors"][0]["field"]) == (
        400,
        "invalid_request",
        "tag",
    )
    assert dispatcher.calls == []


def test_一覧のクエリは_dispatcher_に検証済みで渡る(app: Any, dispatcher: FakeDispatcher) -> None:
    query = {**OWNER, "limit": "7", "cursor": "c1"}
    status, _, _ = call(app, make_event("GET", "/v1/projects", query=query))
    assert status == 200
    _, (_, _, request) = dispatcher.calls[-1]
    assert (request.limit, request.cursor, request.tags) == (7, "c1", ())


@pytest.mark.parametrize("query", [None, {}, {"owner_id": ""}, {"owner_id": "a#b"}])
def test_owner_id_がなければ_400(app: Any, dispatcher: FakeDispatcher, query: Any) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/projects", query=query))
    assert (status, body["error_code"]) == (400, "invalid_request")
    assert body["errors"][0]["field"] == "owner_id"
    assert dispatcher.calls == []


def test_リソースのパスの_id_が長すぎれば_404(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/projects/" + "a" * 129, query=OWNER))
    assert (status, body["error_code"]) == (404, "not_found")
    assert dispatcher.calls == []


def test_リソースの本文の検証(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("POST", "/v1/projects", body={}, query=OWNER))
    assert (status, body["error_code"], body["errors"][0]["field"]) == (
        400,
        "invalid_request",
        "name",
    )
    status, body, _ = call(app, make_event("POST", "/v1/projects", query=OWNER))
    assert (status, body["errors"][0]["field"]) == (400, "body")
    assert dispatcher.calls == []


def test_204_は本文なしで返す(app: Any, dispatcher: FakeDispatcher) -> None:
    dispatcher.delete_project = lambda *args: ApiResponse(status=204, body={})  # type: ignore[method-assign]
    result = app.resolve(make_event("DELETE", PROJECT, query=OWNER), None)
    assert result["statusCode"] == 204
    assert result["body"] == ""


@pytest.mark.parametrize(
    "path_key",
    ["会場", "%E4%BC%9A%E5%A0%B4", "参加_費", "%E5%8F%82%E5%8A%A0_%E8%B2%BB"],
)
def test_info_の_key_はエンコードの有無によらず同じ_key_になる(
    app: Any, dispatcher: FakeDispatcher, path_key: str
) -> None:
    status, _, _ = call(app, make_event("GET", PROJECT + "/info/" + path_key, query=OWNER))
    assert status == 200
    name, (_, _, target, key) = dispatcher.calls[-1]
    assert name == "get_info"
    assert (target.project_id, target.event_id) == ("prj_1", None)
    assert key == path_key.replace("%E4%BC%9A%E5%A0%B4", "会場").replace(
        "%E5%8F%82%E5%8A%A0_%E8%B2%BB", "参加_費"
    )


def test_info_の_key_の不正は_400(app: Any, dispatcher: FakeDispatcher) -> None:
    for path_key in ("a%2Fb", "x" * 101):
        status, body, _ = call(app, make_event("GET", PROJECT + "/info/" + path_key, query=OWNER))
        assert (status, body["error_code"], body["errors"][0]["field"]) == (
            400,
            "invalid_request",
            "key",
        )
    assert dispatcher.calls == []


@pytest.mark.parametrize("base", [PROJECT, EVENT])
@pytest.mark.parametrize(
    ("method", "body"), [("GET", None), ("PUT", {"value": "v"}), ("DELETE", None)]
)
@pytest.mark.parametrize(
    "path_key",
    [
        "会場・アクセス",
        "参加費（税込）",
        "日時、場所",
        "10〜12時",
        "全角\u3000空白",
        "%E4%BC%9A%E5%A0%B4%E3%83%BB%E3%82%A2%E3%82%AF%E3%82%BB%E3%82%B9",
        # パスの正規化やルーティングで解釈が分かれる半角の文字
        ".",
        "..",
        "%2E%2E",
        "a.b",
        "参加 費",
        "参加費(税込)",
        "a+b",
        "a;b",
        "a:b",
    ],
)
def test_info_の_key_に使えない文字はパスが復号済みでも_400(
    app: Any,
    dispatcher: FakeDispatcher,
    base: str,
    method: str,
    body: Any,
    path_key: str,
) -> None:
    """API Gateway が復号したパスを渡しても、ルートの 404 ではなく key の検証の 400 になる。"""
    event = make_event(method, base + "/info/" + path_key, body=body, query=OWNER)
    status, payload, _ = call(app, event)
    assert (status, payload["error_code"], payload["errors"][0]["field"]) == (
        400,
        "invalid_request",
        "key",
    )
    assert "使えない文字" in payload["errors"][0]["reason"]
    assert dispatcher.calls == []


@pytest.mark.parametrize("base", [PROJECT, EVENT])
@pytest.mark.parametrize(
    ("method", "body"), [("GET", None), ("PUT", {"value": "v"}), ("DELETE", None)]
)
@pytest.mark.parametrize("path_key", ["a/b", "a/b/c", "参加/費", "会場・/アクセス"])
def test_info_の_key_の_スラッシュが復号されて届いても_404_ではなく_400(
    app: Any,
    dispatcher: FakeDispatcher,
    base: str,
    method: str,
    body: Any,
    path_key: str,
) -> None:
    """API Gateway が ``%2F`` を ``/`` に復号して渡しても、key の残り全体を検証して 400 にする。"""
    event = make_event(method, base + "/info/" + path_key, body=body, query=OWNER)
    status, payload, _ = call(app, event)
    assert (status, payload["error_code"], payload["errors"][0]["field"]) == (
        400,
        "invalid_request",
        "key",
    )
    assert dispatcher.calls == []


def test_info_の_key_に使える記号は復号済みのパスでもルートに一致する(
    app: Any, dispatcher: FakeDispatcher
) -> None:
    key = "会場_ＡＢ１ー" + INFO_KEY_SYMBOLS + "a"
    for base in (PROJECT, EVENT):
        status, _, _ = call(app, make_event("GET", base + "/info/" + key, query=OWNER))
        assert status == 200
        assert dispatcher.calls[-1][1][-1] == key


def test_info_以外のパスは書き換えない(app: Any, dispatcher: FakeDispatcher) -> None:
    status, body, _ = call(app, make_event("GET", "/v1/projects/a・b", query=OWNER))
    assert (status, body["message"]) == (404, "指定されたパスは存在しません")
    assert dispatcher.calls == []


def test_event_の_info_の_target(app: Any, dispatcher: FakeDispatcher) -> None:
    call(app, make_event("PUT", EVENT + "/info/k", body={"value": "v"}, query=OWNER))
    _, (_, _, target, key, value) = dispatcher.calls[-1]
    assert (target.project_id, target.event_id, key, value) == ("prj_1", "evt_1", "k", "v")


def test_routes_のすべての経路にルートがある(app: Any) -> None:
    """ROUTES の各経路が、リゾルバーに登録されている（未知のパスの 404 にならない）。"""
    for method, pattern, operation in ROUTES:
        path = re.sub(r"\{[^/}]+\}", "x1", pattern)
        _, body, _ = call(app, make_event(method, path, query=OWNER))
        assert body.get("message") != "指定されたパスは存在しません", (method, pattern, operation)
