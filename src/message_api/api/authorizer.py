"""API Gateway の REQUEST 型 Lambda オーソライザー（要件 1、22.1）。

- ``Authorization: Bearer <token>`` のトークンを SHA-256 のハッシュで照合する。
  欠落・登録なし・失効のときは ``Exception("Unauthorized")`` を送出し、API Gateway が 401 にする。
- 認証できたら、API_Client の許可した操作ごとに Allow、許可していない操作ごとに Deny の
  IAM ポリシーを返す（403 の共通エラー形式はゲートウェイレスポンスの担当で、
  タスク 6.2、11.2 で定義する）。
- 約 60 秒のキャッシュは、API Gateway のオーソライザーのキャッシュ
  （TTL 60 秒、IdentitySource は Authorization ヘッダ）で実現する。
  ハンドラ内部にキャッシュは持たない。
  失効・権限変更の反映は最大 60 秒遅れる（要件 1.9）。TTL の設定は CDK 側（タスク 11.2）で行う。
- キャッシュは Authorization ヘッダだけをキーに、メソッドとパスをまたいで共有される。
  そのため、呼び出された操作 1 つだけを判定せず、全経路について Allow と Deny を明示した
  ポリシーを返し、キャッシュを共有しても他の操作を誤って許可しないようにする。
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


def build_policy(client: ApiClientConfig, method_arn: str) -> dict[str, Any]:
    """全経路について、許可した操作は Allow、それ以外は Deny の IAM ポリシーを作る。"""
    base_arn = "/".join(method_arn.split("/")[:2])
    allow: list[str] = []
    deny: list[str] = []
    for method, pattern, operation in ROUTES:
        resource = _resource_arn(base_arn, method, pattern)
        (allow if is_allowed(client, operation) else deny).append(resource)
    statements: list[dict[str, Any]] = []
    if allow:
        statements.append({"Action": "execute-api:Invoke", "Effect": "Allow", "Resource": allow})
    if deny:
        statements.append({"Action": "execute-api:Invoke", "Effect": "Deny", "Resource": deny})
    return {"Version": "2012-10-17", "Statement": statements}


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
