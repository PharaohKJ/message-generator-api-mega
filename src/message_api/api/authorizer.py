"""API Gateway の REQUEST 型 Lambda オーソライザー（要件 1、22.1）。

- ``Authorization: Bearer <token>`` のトークンを SHA-256 のハッシュで照合する。
  欠落・登録なし・失効のときは ``Exception("Unauthorized")`` を送出し、API Gateway が 401 にする。
- 認証できたら、呼ばれた経路（メソッドとパス）の操作を ``ROUTES`` から求め、その操作を API_Client が
  許可していれば Allow、していなければ Deny の IAM ポリシーを返す（403 の共通エラー形式は
  ゲートウェイレスポンスの担当）。
- ポリシーは、呼ばれた経路 1 つだけを対象にする。IAM の Resource の ``*`` は ``/`` もまたぐので、
  全経路をまとめた Allow と Deny を返すと、``GET /v1/projects/*`` の Deny が
  ``GET /v1/projects/{id}/info/{key}`` にも一致し、info を許可された Client が拒否されてしまう。
  1 経路ずつ判定すれば、許可した操作は通り、許可していない操作は拒否される。
- キャッシュは API Gateway のオーソライザーのキャッシュ（TTL 60 秒）で行う。IdentitySource は
  Authorization ヘッダ、``context.httpMethod``、``context.resourcePath``（CDK で設定）で、経路の
  テンプレートごとに別のキャッシュになる。ポリシーが正しく働くのは、この前提が成り立つときだけ。
  キャッシュのキーが Authorization ヘッダだけになると、上位の経路の Allow が配下の経路にも一致する
  （例: ``GET /v1/projects/*`` の Allow は ``GET /v1/projects/{id}/info/{key}`` にも一致し、
  許可していない操作が通る）。そのため IdentitySource を変えてはならない。API 層も、context の
  ``allowed_operations`` にない操作を 403 にして、同じ判定を重ねる（``route_support.observed``）。
  失効・権限変更の反映は最大 60 秒遅れる（要件 1.9）。
"""

from __future__ import annotations

import os
import re
from typing import Any, Protocol

from message_api.domain.api_client import (
    ROUTES,
    ApiClientConfig,
    authenticate,
    hash_token,
    is_allowed,
)

UNAUTHORIZED_MESSAGE = "Unauthorized"
_BEARER = re.compile(r"^Bearer\s+(\S+)$", re.IGNORECASE)
_PATH_PARAMETER = re.compile(r"\{[^/}]+\}")


class ApiClientLookup(Protocol):
    """オーソライザーが使うストアの最小のインターフェース。"""

    def get_by_token_hash(self, token_hash: str) -> ApiClientConfig | None: ...


_store: ApiClientLookup | None = None


def _get_store() -> ApiClientLookup:
    """ストアを遅延初期化する（モジュールの読み込み時に AWS へ接続しない）。"""
    global _store
    if _store is None:
        import boto3

        from message_api.infra.api_client_store import DynamoApiClientStore

        table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
        _store = DynamoApiClientStore(table)
    return _store


def extract_token(event: dict[str, Any]) -> str | None:
    """Authorization ヘッダ（大文字小文字を区別しない）から Bearer トークンを取り出す。"""
    headers = event.get("headers") or {}
    for name, value in headers.items():
        if name.lower() == "authorization" and isinstance(value, str):
            match = _BEARER.match(value.strip())
            return match.group(1) if match else None
    return None


def resolve_usage_identifier_key(client: ApiClientConfig, event: dict[str, Any]) -> str:
    """Usage Plan の流量キー（usageIdentifierKey）を決める。

    初版の流量キーは API_Client 単位。将来、Rails 側のプロジェクト単位で流量を制限するときは、
    ここでリクエストのプロジェクト識別子（``event`` から読む）に応じて返すキーを変える。
    """
    return client.usage_identifier_key


def _resource_arn(base_arn: str, method: str, pattern: str) -> str:
    """経路のパターンから IAM の Resource を作る。パスパラメータは * にする。"""
    return f"{base_arn}/{method}{_PATH_PARAMETER.sub('*', pattern)}"


def _called_route(method_arn: str) -> tuple[str, str | None, str]:
    """``methodArn`` から、(基底の ARN、メソッド、パス) を取り出す。

    ``arn:aws:execute-api:<region>:<account>:<api>/<stage>/<METHOD>/<path>`` の形。
    """
    parts = method_arn.split("/", 3)
    base_arn = "/".join(parts[:2])
    if len(parts) < 3:
        return base_arn, None, ""
    return base_arn, parts[2], "/" + parts[3] if len(parts) > 3 else "/"


def _matching_pattern(method: str, path: str) -> tuple[str, str] | None:
    """呼ばれた経路に一致する ``ROUTES`` の (パターン、操作名)。なければ None。"""
    for route_method, pattern, operation in ROUTES:
        if route_method == method.upper() and _same_shape(pattern, path):
            return pattern, operation
    return None


def _same_shape(pattern: str, path: str) -> bool:
    expected = pattern.strip("/").split("/")
    actual = path.strip("/").split("/")
    return len(expected) == len(actual) and all(
        e.startswith("{") or e == a for e, a in zip(expected, actual, strict=True)
    )


def build_policy(client: ApiClientConfig, method_arn: str) -> dict[str, Any]:
    """呼ばれた経路 1 つについて、許可した操作なら Allow、それ以外は Deny の IAM ポリシーを作る。

    経路が ``ROUTES`` にないときは、呼ばれた ``methodArn`` そのものを Deny にする。
    """
    base_arn, method, path = _called_route(method_arn)
    matched = None if method is None else _matching_pattern(method, path)
    if matched is None or method is None:
        effect, resource = "Deny", method_arn
    else:
        pattern, operation = matched
        effect = "Allow" if is_allowed(client, operation) else "Deny"
        resource = _resource_arn(base_arn, method.upper(), pattern)
    return {
        "Version": "2012-10-17",
        "Statement": [{"Action": "execute-api:Invoke", "Effect": effect, "Resource": [resource]}],
    }


def authorize(event: dict[str, Any], store: ApiClientLookup) -> dict[str, Any]:
    """認証と権限の判定を行い、応答を返す。

    認証に失敗したら、API Gateway が 401 にする例外を送出する。
    """
    token = extract_token(event)
    if not token:
        raise Exception(UNAUTHORIZED_MESSAGE)
    candidate = store.get_by_token_hash(hash_token(token))
    client = authenticate(token, [candidate] if candidate else [])
    if client is None:
        raise Exception(UNAUTHORIZED_MESSAGE)

    return {
        "principalId": client.client_id,
        "policyDocument": build_policy(client, event.get("methodArn", "")),
        "context": {
            "api_client_id": client.client_id,
            "allowed_operations": ",".join(sorted(client.allowed_operations)),
            "retention_days": client.retention_days,
            "daily_job_limit": client.daily_job_limit,
        },
        "usageIdentifierKey": resolve_usage_identifier_key(client, event),
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda のエントリーポイント。"""
    return authorize(event, _get_store())
