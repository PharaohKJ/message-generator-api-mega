"""API Gateway が自分で返すエラーの本文を、共通のエラー形式にそろえる定義（要件 14.1、22.3）。

API Gateway は、認証の失敗（401）、拒否（403。API キーが無効なときなど）、流量超過（429）、
本文の検証の失敗（400）、本文の過大（413）などを、Lambda を呼ばずに自分で返す。既定の本文は
`{"message": "..."}` だけで OpenAPI の ErrorResponse と合わないため、ゲートウェイレスポンスで
固定の JSON に置き換える。

本文は固定のテンプレートにし、リクエストの値や `$context` の値を埋め込まない。
テンプレートは VTL として解釈されるので、メッセージに `$` と `#` を含めない（テストで確かめる）。
エラーコードと retryable の対応は、``message_api.domain.errors`` の対応表と一致させる
（cdk/tests/test_gateway_responses.py が確かめる）。
"""

import json
from dataclasses import dataclass

from aws_cdk import aws_apigateway as apigw

# 429 の Retry-After（秒）。要件 22.3 は 1 以上の整数を求める。
# 1 秒あたりの流量制限は Usage Plan のトークンバケットで、補充は秒単位で進む。
# 1 秒待てば少なくとも 1 件分が補充されるため、固定値は 1 にする。
# ゲートウェイレスポンスは固定値しか返せないので、待ち時間の長い QUOTA_EXCEEDED
# （Usage Plan の期間上限。初版は設定しない）にも同じ値を使う。
RETRY_AFTER_SECONDS = 1


@dataclass(frozen=True)
class GatewayErrorSpec:
    """ゲートウェイレスポンス 1 件の定義。"""

    response_type: apigw.ResponseType
    # None のときは API Gateway が決める既定のステータスのまま（DEFAULT_4XX、DEFAULT_5XX）
    status_code: str | None
    error_code: str
    message: str
    retryable: bool
    retry_after: int | None = None


_FORBIDDEN_MESSAGE = "この操作は許可されていません"
_NOT_FOUND_MESSAGE = "指定されたパスは存在しません"
_INTERNAL_MESSAGE = "内部エラーが発生しました"

GATEWAY_ERRORS: tuple[GatewayErrorSpec, ...] = (
    GatewayErrorSpec(
        apigw.ResponseType.UNAUTHORIZED, "401", "unauthorized", "認証情報を確認できません", False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.ACCESS_DENIED, "403", "forbidden", _FORBIDDEN_MESSAGE, False
    ),
    # API キー（流量キー）、署名、WAF の拒否も、呼び出し元から見れば権限がない応答にそろえる
    GatewayErrorSpec(
        apigw.ResponseType.INVALID_API_KEY, "403", "forbidden", _FORBIDDEN_MESSAGE, False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.EXPIRED_TOKEN, "403", "forbidden", _FORBIDDEN_MESSAGE, False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.INVALID_SIGNATURE, "403", "forbidden", _FORBIDDEN_MESSAGE, False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.WAF_FILTERED, "403", "forbidden", _FORBIDDEN_MESSAGE, False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.THROTTLED,
        "429",
        "rate_limit_exceeded",
        "1 秒あたりのリクエスト数の上限を超えました",
        True,
        RETRY_AFTER_SECONDS,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.QUOTA_EXCEEDED,
        "429",
        "rate_limit_exceeded",
        "リクエスト数の上限を超えました",
        True,
        RETRY_AFTER_SECONDS,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.BAD_REQUEST_BODY,
        "400",
        "invalid_request",
        "リクエスト本文を解釈できません",
        False,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.BAD_REQUEST_PARAMETERS,
        "400",
        "invalid_request",
        "リクエストのパラメーターが正しくありません",
        False,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.REQUEST_TOO_LARGE,
        "413",
        "request_too_large",
        "リクエスト本文が大きすぎます",
        False,
    ),
    # 存在しないパスは、API Gateway では MISSING_AUTHENTICATION_TOKEN（既定は 403）になる
    GatewayErrorSpec(
        apigw.ResponseType.MISSING_AUTHENTICATION_TOKEN,
        "404",
        "not_found",
        _NOT_FOUND_MESSAGE,
        False,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.RESOURCE_NOT_FOUND, "404", "not_found", _NOT_FOUND_MESSAGE, False
    ),
    GatewayErrorSpec(
        apigw.ResponseType.INTEGRATION_TIMEOUT,
        "504",
        "timeout",
        "処理が時間内に完了しませんでした",
        True,
    ),
    # 既定は 504。504 は timeout の HTTP ステータスなので、internal_error の 500 にそろえる。
    GatewayErrorSpec(
        apigw.ResponseType.INTEGRATION_FAILURE, "500", "internal_error", _INTERNAL_MESSAGE, False
    ),
    # 上で個別に定めていない 4xx、5xx の受け皿。ステータスは API Gateway の既定のまま。
    GatewayErrorSpec(
        apigw.ResponseType.DEFAULT_4_XX,
        None,
        "invalid_request",
        "リクエストが正しくありません",
        False,
    ),
    GatewayErrorSpec(
        apigw.ResponseType.DEFAULT_5_XX, None, "internal_error", _INTERNAL_MESSAGE, False
    ),
)


def error_body_template(spec: GatewayErrorSpec) -> str:
    """ErrorResponse の JSON の固定テンプレートを返す。job_id は null、errors は空にする。"""
    body = {
        "error_code": spec.error_code,
        "message": spec.message,
        "retryable": spec.retryable,
        "job_id": None,
        "errors": [],
    }
    return json.dumps(body, ensure_ascii=False)


def response_headers(spec: GatewayErrorSpec) -> dict[str, str]:
    """ゲートウェイレスポンスのヘッダ。値は静的な文字列として単一引用符で囲む。"""
    headers = {"Content-Type": "'application/json'"}
    if spec.retry_after is not None:
        headers["Retry-After"] = f"'{spec.retry_after}'"
    return headers


def add_gateway_responses(api: apigw.RestApi) -> list[apigw.GatewayResponse]:
    """REST API にゲートウェイレスポンスを追加する。

    変更が既存のステージに反映されるよう、定義の内容を Deployment の論理 ID に含める。
    """
    responses = []
    for spec in GATEWAY_ERRORS:
        responses.append(
            api.add_gateway_response(
                f"Gw{spec.response_type.response_type}",
                type=spec.response_type,
                status_code=spec.status_code,
                response_headers=response_headers(spec),
                templates={"application/json": error_body_template(spec)},
            )
        )
    deployment = api.latest_deployment
    if deployment is not None:
        deployment.add_to_logical_id(
            json.dumps(
                {
                    spec.response_type.response_type: error_body_template(spec)
                    for spec in GATEWAY_ERRORS
                }
            )
        )
    return responses
