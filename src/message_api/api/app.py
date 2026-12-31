"""API ハンドラ。Powertools の Event Handler でルーティングし、共通のエラー形式で応答する。

役割（要件 14.1、14.2、14.7、17.5）:
- ルートは ``routes/*.py`` に分け、``create_app`` が各モジュールの ``register`` を呼んで登録する。
- 例外ハンドラ（``ApiError``、未接続、予期しない例外、未知のパス）を登録し、共通のエラー形式で
  応答する。
- Info のパスの key に、ルートに一致しない文字（key に使えない文字）があれば、振り分けの前に
  エンコードし直して、未知のパスの 404 ではなく key の検証の 400 にする
  （``route_support.encode_info_key_path``）。
- ユースケース層は ``Dispatcher`` を介して呼ぶ。認証は API Gateway とオーソライザーの担当で、
  ここでは ``requestContext.authorizer`` の context から呼び出し元の API_Client を読むだけにする
  （``route_support.py``）。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher, NotConnectedError
from message_api.api.route_support import (
    MAX_BODY_BYTES,
    encode_info_key_path,
    error_response_body,
    error_to_response,
    json_response,
    read_json_body,
)
from message_api.api.routes import catalog, documents, events, generation, info, owners, projects
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error

logger = logging.getLogger(__name__)

__all__ = [
    "MAX_BODY_BYTES",
    "create_app",
    "error_response_body",
    "error_to_response",
    "read_json_body",
]


class _Resolver(APIGatewayRestResolver):
    """Info のパスの key を、ルートに一致する形に直してから振り分けるリゾルバー。"""

    def resolve(self, event: Mapping[str, Any], context: Any) -> dict[str, Any]:
        return super().resolve(encode_info_key_path(event), context)


def create_app(dispatcher: Dispatcher) -> APIGatewayRestResolver:
    """全操作のルートを持つ APIGatewayRestResolver を作る。

    Args:
        dispatcher: ユースケース層への呼び出し口。依存性の注入で受け取る。
    """
    app = _Resolver()

    @app.exception_handler(ApiError)
    def _handle_api_error(exc: ApiError) -> Response:
        return error_to_response(exc)

    @app.exception_handler(NotConnectedError)
    def _handle_not_connected(exc: NotConnectedError) -> Response:
        # ユースケース層の接続前だけの応答。本文は共通のエラー形式にそろえ、
        # エラーコードは internal_error、HTTP ステータスは未実装を示す 501 にする。
        error = ApiError(build_error(ErrorCode.INTERNAL_ERROR, str(exc)))
        return json_response(501, error_response_body(error), {})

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

    for module in (catalog, projects, events, info, documents, generation, owners):
        module.register(app, dispatcher)
    return app
