"""ルートが共有する部品（観測、本文・呼び出し元・クエリの読み取り、エラー応答）。

``app.py`` と ``routes/*.py`` が使う。認証と権限の判定は API Gateway とオーソライザーの担当で、
ここでは ``requestContext.authorizer`` の context を読む。あわせて、ルートの操作が context の
``allowed_operations`` にないときは 403 にする（``observed``）。

入力の検証は Powertools の ``enable_validation`` ではなく ``validation.py`` と
``validation_resources.py`` で行う。複数の問題の集約、unsupported_value と invalid_request の
優先順位、共通のエラー形式を要件どおりに保つため。
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import re
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any, TypeVar
from urllib.parse import quote, unquote

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response, content_types

from message_api.api.dispatcher import ApiResponse, CallerContext, NotConnectedError
from message_api.api.validation import ID_FIELD_MAX, IDEMPOTENCY_KEY_MAX
from message_api.api.validation_resources import (
    is_info_key_char,
    is_valid_path_id,
    validate_info_key,
    validate_owner_id,
)
from message_api.app.resource_common import translate_repository_errors
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error, error_body_to_dict
from message_api.domain.models import ErrorItem
from message_api.observability import RequestObservation, request_observability

# 冪等性のキーを受けるヘッダの名前（任意）
IDEMPOTENCY_HEADER = "Idempotency-Key"
# リクエスト本文の上限（要件 14.7）
MAX_BODY_BYTES = 262_144
# Info の key を指定するパス（Project と Event）。key の部分を取り出す
_INFO_KEY_PATH = re.compile(r"^(?P<head>/v1/projects/[^/]+/(?:events/[^/]+/)?info/)(?P<key>[^/]+)$")

# 観測結果。``respond`` と本文の読み取りが Job_ID と Correlation_ID を記録する。
_CURRENT_OBSERVATION: ContextVar[RequestObservation | None] = ContextVar(
    "message_api_observation", default=None
)

_F = TypeVar("_F", bound=Callable[..., Any])


def error_response_body(error: ApiError) -> dict[str, Any]:
    """ApiError を OpenAPI の ErrorResponse の辞書にする（要件 14.1）。

    job_id（なければ null）と errors（なければ空）を含む共通の形にする。
    """
    return error_body_to_dict(error.error, error.quota_reset_at)


def json_response(status: int, body: Mapping[str, Any], headers: Mapping[str, str]) -> Response:
    """JSON の応答を組み立てる。204 は本文なし。"""
    if status == 204:
        return Response(
            status_code=204,
            content_type=content_types.APPLICATION_JSON,
            body="",
            headers=dict(headers),
        )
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
    return json_response(error.http_status, error_response_body(error), headers)


def respond(result: ApiResponse) -> Response:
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
    return json_response(result.status, result.body, result.headers)


def note_correlation_id(payload: Any) -> None:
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


def ensure_operation_allowed(event: Mapping[str, Any], operation: str) -> None:
    """オーソライザーの context の ``allowed_operations`` に操作がなければ 403 にする。

    許可の判定は API Gateway がオーソライザーのポリシーで行う。ポリシーは呼ばれた経路 1 つだけを
    対象にするので、オーソライザーのキャッシュが経路をまたいで共有されると、上位の経路の Allow
    （例 ``GET /v1/projects/*``）が配下の経路にも一致してしまう。ここで同じ判定をもう一度行い、
    キャッシュの設定によらず、許可していない操作を通さないようにする。
    """
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    operations = str(authorizer.get("allowed_operations") or "").split(",")
    if operation not in operations:
        raise ApiError(build_error(ErrorCode.FORBIDDEN, "この操作は許可されていません"))


def authorizer_client_id(event: Mapping[str, Any]) -> str | None:
    """観測用に、認証済みの API_Client の識別子を読む（なければ None）。"""
    authorizer = (event.get("requestContext") or {}).get("authorizer") or {}
    client_id = authorizer.get("api_client_id")
    return client_id if isinstance(client_id, str) and client_id else None


def read_query(event: Mapping[str, Any]) -> dict[str, list[str]]:
    """クエリパラメータを、名前ごとの値の並びで返す（同じ名前の複数指定を保つ）。"""
    multi = event.get("multiValueQueryStringParameters")
    if multi:
        return {name: list(values) for name, values in multi.items()}
    single = event.get("queryStringParameters") or {}
    return {name: [value] for name, value in single.items()}


def read_owner_id(event: Mapping[str, Any]) -> str:
    """クエリの ``owner_id`` を読んで検証する（必須。ない・範囲外は 400）。"""
    values = read_query(event).get("owner_id")
    return validate_owner_id(values[0] if values else None)


def read_idempotency_key(event: Mapping[str, Any]) -> str | None:
    """ヘッダ ``Idempotency-Key``（大文字小文字を区別しない）を読む。任意で、なければ None。

    付いているときは 1〜255 文字でなければならない（範囲外は 400 invalid_request）。
    ヘッダがなければ、再送の判定をしない。
    """
    headers = event.get("headers") or {}
    for name, value in headers.items():
        if name.lower() != IDEMPOTENCY_HEADER.lower() or value is None:
            continue
        if not 1 <= len(str(value)) <= IDEMPOTENCY_KEY_MAX:
            raise ApiError(
                build_error(
                    ErrorCode.INVALID_REQUEST,
                    "リクエストに 1 件の問題があります。errors に項目と理由を示します",
                    errors=(
                        ErrorItem(
                            field=IDEMPOTENCY_HEADER,
                            reason=f"1 文字以上 {IDEMPOTENCY_KEY_MAX} 文字以下でなければなりません",
                        ),
                    ),
                )
            )
        return str(value)
    return None


def check_path_id(name: str, value: str) -> str:
    """パスの ID が 1〜128 文字であることを確かめる。範囲外は 400（旧い生成のルート）。"""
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


def resource_path_id(value: str) -> str:
    """リソースのパスの ID を確かめる。形が不正なものは、存在しないものと同じ 404 にする。"""
    if not is_valid_path_id(value):
        raise ApiError(build_error(ErrorCode.NOT_FOUND, "指定されたリソースは見つかりません。"))
    return value


def read_info_key(raw: str) -> str:
    """パスの ``{key}`` を取り出す。

    API Gateway はパスの一部をパーセントエンコードのまま渡すことも、復号して渡すこともあるので、
    ``unquote`` を 1 回かける。key は ``%`` を含められない規則なので、復号済みの値にかけても
    結果は変わらない。
    """
    return validate_info_key(unquote(raw))


def encode_info_key_path(event: Mapping[str, Any]) -> Mapping[str, Any]:
    """Info のパスの key のうち、key に使えない文字をパーセントエンコードしたイベントを返す。

    Powertools のルートのパラメータは、``\\w`` と一部の ASCII 記号にしか一致しない。API Gateway が
    復号したパスを渡すと、「・」「（」や全角の空白などを含む key はルートに一致せず、未知のパスの
    404 になる。そうした文字をエンコードし直してルートに一致させ、``read_info_key`` の検証で
    400 ``invalid_request`` にする。``%`` と key に使える文字はそのままにするので、エンコード
    したままのパスは変わらない。Info のパスでなければ、イベントをそのまま返す。
    """
    path = event.get("path")
    if not isinstance(path, str):
        return event
    match = _INFO_KEY_PATH.match(path)
    if match is None:
        return event
    key = match["key"]
    encoded = "".join(ch if ch == "%" or is_info_key_char(ch) else quote(ch, safe="") for ch in key)
    if encoded == key:
        return event
    return {**event, "path": match["head"] + encoded}


def observed(app: APIGatewayRestResolver, operation: str) -> Callable[[_F], _F]:
    """ルートをログとメトリクスの記録で囲む（ヘルスチェックには付けない。要件 23.1、23.4）。

    認証済みの呼び出し（context に ``api_client_id`` がある）では、操作が ``allowed_operations``
    にあることを確かめる（``ensure_operation_allowed``）。context がなければ、ルートが
    ``read_caller`` で 401 にする。ユースケースが変換しなかった repository の例外は、
    ``translate_repository_errors`` で共通のエラー形式にする。
    """

    def decorator(func: _F) -> _F:
        @functools.wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with request_observability(operation) as obs:
                raw_event = app.current_event.raw_event
                obs.api_client_id = authorizer_client_id(raw_event)
                token = _CURRENT_OBSERVATION.set(obs)
                try:
                    if obs.api_client_id is not None:
                        ensure_operation_allowed(raw_event, operation)
                    with translate_repository_errors():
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
