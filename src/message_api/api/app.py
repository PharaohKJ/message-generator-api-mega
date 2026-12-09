"""API ハンドラ。Powertools の Event Handler でルーティングし、共通のエラー形式で応答する。

役割（要件 14.1、14.2、14.7、17.5）:
- openapi/message-api-v1.yaml の 9 操作のルーティング。
- リクエスト本文の大きさ（256 KB）と JSON の検査、``validation.py`` による入力の検証。
- ``ApiError`` を OpenAPI の ErrorResponse（共通形式）の JSON と HTTP ステータスに変換する。
- ユースケース層は ``Dispatcher`` を介して呼ぶ。認証と権限の判定は API Gateway とオーソライザーの
  担当で、ここでは ``requestContext.authorizer`` の context を読むだけにする。

入力の検証は Powertools の ``enable_validation`` ではなく ``validation.py`` で行う。
複数の問題の集約、unsupported_value と invalid_request の優先順位、共通のエラー形式を
要件どおりに保つため。
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import logging
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any, TypeVar

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types

from message_api.api.dispatcher import (
    ApiResponse,
    CallerContext,
    Dispatcher,
    NotConnectedError,
)
from message_api.api.validation import (
    ID_FIELD_MAX,
    validate_generation_request,
    validate_regeneration_request,
)
from message_api.domain.api_client import (
    CANDIDATES_READ,
    JOBS_CREATE,
    JOBS_READ,
    JOBS_REGENERATE,
    OWNERS_DELETE,
    PLATFORMS_READ,
    STYLE_PRESETS_READ,
)
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error, error_body_to_dict
from message_api.domain.models import ErrorItem
from message_api.observability import RequestObservation, request_observability

logger = logging.getLogger(__name__)

# リクエスト本文の上限（要件 14.7）
MAX_BODY_BYTES = 262_144

# 観測結果。``_respond`` と本文の読み取りが Job_ID と Correlation_ID を記録する。
_CURRENT_OBSERVATION: ContextVar[RequestObservation | None] = ContextVar(
    "message_api_observation", default=None
)

_F = TypeVar("_F", bound=Callable[..., Any])


def error_response_body(error: ApiError) -> dict[str, Any]:
    """ApiError を OpenAPI の ErrorResponse の辞書にする（要件 14.1）。

    job_id（なければ null）と errors（なければ空）を含む共通の形にする。
    """
    return error_body_to_dict(error.error, error.quota_reset_at)


def _json_response(status: int, body: Mapping[str, Any], headers: Mapping[str, str]) -> Response:
    """JSON の応答を組み立てる。"""
    return Response(
        status_code=status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body, ensure_ascii=False),
        headers=dict(headers),
    )


def error_to_response(error: ApiError) -> Response:
    """ApiError を共通のエラー形式の HTTP 応答にする。"""
    headers: dict[str, str] = {}
    if error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    return _json_response(error.http_status, error_response_body(error), headers)


def _respond(result: ApiResponse) -> Response:
    """ユースケース層の応答を HTTP 応答にする。観測結果に応答の状態と Job_ID を記録する。"""
    obs = _CURRENT_OBSERVATION.get()
    if obs is not None:
        job_id = result.body.get("job_id")
        correlation_id = result.body.get("correlation_id")
        obs.set_result(
            result.status,
            job_ids=[job_id] if isinstance(job_id, str) else [],
            correlation_id=correlation_id if isinstance(correlation_id, str) else None,
        )
    return _json_response(result.status, result.body, result.headers)


def _note_correlation_id(payload: Any) -> None:
    """リクエスト本文の Correlation_ID を観測結果に記録する（検証に失敗しても記録する）。"""
    obs = _CURRENT_OBSERVATION.get()
    if obs is not None and isinstance(payload, dict):
        value = payload.get("correlation_id")
        if isinstance(value, str):
            obs.correlation_id = value


def _invalid_body(reason: str) -> ApiError:
    """本文を解釈できないときの invalid_request（要件 14.2）。"""
    return ApiError(
        build_error(
            ErrorCode.INVALID_REQUEST,
            "リクエスト本文を解釈できません",
            errors=(ErrorItem(field="body", reason=reason),),
        )
    )


def read_json_body(event: Mapping[str, Any]) -> Any:
    """API Gateway のイベントから本文を取り出し、大きさを確かめて JSON として解釈する。

    Raises:
        ApiError: 256 KB を超えるとき（request_too_large）、JSON として解釈できないとき
            （invalid_request）。
    """
    raw = event.get("body")
    if raw is None or raw == "":
        raise _invalid_body("リクエスト本文が空です")
    if event.get("isBase64Encoded"):
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise _invalid_body("本文の base64 を解釈できません") from None
    else:
        data = raw.encode("utf-8", errors="surrogatepass")
    if len(data) > MAX_BODY_BYTES:
        raise ApiError(
            build_error(
                ErrorCode.REQUEST_TOO_LARGE,
                f"リクエスト本文が {MAX_BODY_BYTES} バイト（256 KB）を超えています",
            )
        )
    try:
        return json.loads(data.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError):
        raise _invalid_body("JSON として解釈できません") from None


def _reject_constant(name: str) -> Any:
    """NaN や Infinity を JSON の値として受け付けない。"""
    raise ValueError(f"JSON の値として使えません: {name}")


def read_caller(event: Mapping[str, Any]) -> CallerContext:
    """``requestContext.authorizer`` の context から呼び出し元の情報を読む。

    オーソライザーが渡す値は ``api_client_id`` と、許可した操作のカンマ区切り
    ``allowed_operations``。``api_client_id`` がなければ認証を確認できないので 401 にする。
    """
    request_context = event.get("requestContext") or {}
    authorizer = request_context.get("authorizer") or {}
    client_id = authorizer.get("api_client_id")
    if not isinstance(client_id, str) or not client_id:
        raise ApiError(build_error(ErrorCode.UNAUTHORIZED, "認証情報を確認できません"))
    operations = authorizer.get("allowed_operations") or ""
    allowed = frozenset(op for op in str(operations).split(",") if op)
    return CallerContext(
        api_client_id=client_id,
        allowed_operations=allowed,
        retention_days=_optional_positive_int(authorizer.get("retention_days")),
        daily_job_limit=_optional_positive_int(authorizer.get("daily_job_limit")),
    )


def _optional_positive_int(value: Any) -> int | None:
    """オーソライザーの context の値（API Gateway は文字列で渡す）を正の整数にする。"""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 1 else None


def _authorizer_client_id(event: Mapping[str, Any]) -> str | None:
    """観測用に、認証済みの API_Client の識別子を読む（なければ None）。"""
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    client_id = authorizer.get("api_client_id")
    return client_id if isinstance(client_id, str) and client_id else None


def _check_path_id(name: str, value: str) -> str:
    """パスの ID が 1〜128 文字であることを確かめる（OpenAPI の定義）。"""
    length = len(value)
    if length < 1 or length > ID_FIELD_MAX:
        raise ApiError(
            build_error(
                ErrorCode.INVALID_REQUEST,
                "パスの指定が正しくありません",
                errors=(
                    ErrorItem(
                        field=name,
                        reason=f"1 文字以上 {ID_FIELD_MAX} 文字以下でなければなりません",
                    ),
                ),
            )
        )
    return value


def create_app(dispatcher: Dispatcher) -> APIGatewayRestResolver:
    """9 操作のルートを持つ APIGatewayRestResolver を作る。

    Args:
        dispatcher: ユースケース層への呼び出し口。依存性の注入で受け取る。
    """
    app = APIGatewayRestResolver()

    def event() -> Mapping[str, Any]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    def observed(operation: str) -> Callable[[_F], _F]:
        """ルートをログとメトリクスの記録で囲む（ヘルスチェックには付けない。要件 23.1、23.4）。"""

        def decorator(func: _F) -> _F:
            @functools.wraps(func)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                with request_observability(operation) as obs:
                    obs.api_client_id = _authorizer_client_id(event())
                    token = _CURRENT_OBSERVATION.set(obs)
                    try:
                        return func(*args, **kwargs)
                    except ApiError as exc:
                        job_id = exc.error.job_id
                        obs.set_result(
                            exc.http_status,
                            exc.error.error_code.value,
                            job_ids=[job_id] if job_id else [],
                        )
                        raise
                    except NotConnectedError:
                        obs.set_result(501, ErrorCode.INTERNAL_ERROR.value)
                        raise
                    except Exception:
                        obs.set_result(500, ErrorCode.INTERNAL_ERROR.value)
                        raise
                    finally:
                        _CURRENT_OBSERVATION.reset(token)

            return wrapper  # type: ignore[return-value]

        return decorator

    @app.exception_handler(ApiError)
    def _handle_api_error(exc: ApiError) -> Response:
        return error_to_response(exc)

    @app.exception_handler(NotConnectedError)
    def _handle_not_connected(exc: NotConnectedError) -> Response:
        # ユースケース層の接続前だけの応答。本文は共通のエラー形式にそろえ、
        # エラーコードは internal_error、HTTP ステータスは未実装を示す 501 にする。
        error = ApiError(build_error(ErrorCode.INTERNAL_ERROR, str(exc)))
        return _json_response(501, error_response_body(error), {})

    @app.exception_handler(Exception)
    def _handle_unexpected(exc: Exception) -> Response:
        # 予期しない例外。詳細は応答に出さず、ログにだけ出す（要件 14.8）。
        logger.exception("予期しない例外が発生した")
        return error_to_response(
            ApiError(build_error(ErrorCode.INTERNAL_ERROR, "内部エラーが発生しました"))
        )

    @app.not_found
    def _handle_not_found(exc: Exception) -> Response:
        return error_to_response(
            ApiError(build_error(ErrorCode.NOT_FOUND, "指定されたパスは存在しません"))
        )

    @app.get("/health")
    def get_health() -> Response:
        return _respond(dispatcher.health())

    @app.get("/v1/platforms")
    @observed(PLATFORMS_READ)
    def list_platforms() -> Response:
        return _respond(dispatcher.list_platforms(read_caller(event())))

    @app.get("/v1/style-presets")
    @observed(STYLE_PRESETS_READ)
    def list_style_presets() -> Response:
        return _respond(dispatcher.list_style_presets(read_caller(event())))

    @app.post("/v1/generation-jobs")
    @observed(JOBS_CREATE)
    def create_generation_job() -> Response:
        caller = read_caller(event())
        payload = read_json_body(event())
        _note_correlation_id(payload)
        request = validate_generation_request(payload, dispatcher.validation_context(caller))
        return _respond(dispatcher.create_generation_job(caller, request))

    @app.get("/v1/generation-jobs/<job_id>")
    @observed(JOBS_READ)
    def get_generation_job(job_id: str) -> Response:
        caller = read_caller(event())
        return _respond(dispatcher.get_generation_job(caller, _check_path_id("job_id", job_id)))

    @app.post("/v1/generation-jobs/<job_id>/regenerations")
    @observed(JOBS_REGENERATE)
    def create_regeneration(job_id: str) -> Response:
        caller = read_caller(event())
        _check_path_id("job_id", job_id)
        payload = read_json_body(event())
        _note_correlation_id(payload)
        request = validate_regeneration_request(payload, dispatcher.validation_context(caller))
        return _respond(dispatcher.create_regeneration(caller, job_id, request))

    @app.get("/v1/candidates")
    @observed(CANDIDATES_READ)
    def search_candidates() -> Response:
        caller = read_caller(event())
        query = dict(app.current_event.query_string_parameters or {})
        return _respond(dispatcher.search_candidates(caller, query))

    @app.get("/v1/candidates/<candidate_id>")
    @observed(CANDIDATES_READ)
    def get_candidate(candidate_id: str) -> Response:
        caller = read_caller(event())
        return _respond(
            dispatcher.get_candidate(caller, _check_path_id("candidate_id", candidate_id))
        )

    @app.delete("/v1/owners/<owner_id>")
    @observed(OWNERS_DELETE)
    def delete_owner(owner_id: str) -> Response:
        caller = read_caller(event())
        return _respond(dispatcher.delete_owner(caller, _check_path_id("owner_id", owner_id)))

    return app
