"""API Gateway の REQUEST 型 Lambda オーソライザー（要件 1、22.1）。

- ``Authorization: Bearer <token>`` のトークンを SHA-256 のハッシュで照合する。
  欠落・登録なし・失効のときは ``Exception("Unauthorized")`` を送出し、API Gateway が 401 にする。
- 認証できたら、その API_Client に、ステージのすべての経路（``<api>/<stage>/*``）を許可する IAM
  ポリシーを返す。操作ごとの許可は持たない（要件 1.2）。API_Client の間の分離は、オーソライザーでは
  なく、データのキー（``CLIENT#<client_id>#...``）で行う。API 層は context の ``api_client_id``
  から呼び出し元を決め、別の API_Client のデータには到達しない（design の「認可」）。
- キャッシュは API Gateway のオーソライザーのキャッシュ（TTL 60 秒）で行う。IdentitySource は
  Authorization ヘッダだけ（CDK で設定）。ポリシーはステージのすべての経路を対象にし、context は
  経路によらないので、トークンごとのキャッシュを経路をまたいで使ってよい。
  失効の反映は最大 60 秒遅れる（要件 1.9）。
"""

from __future__ import annotations

import os
import re
from typing import Any, Protocol

from message_api.domain.api_client import ApiClientConfig, authenticate, hash_token

UNAUTHORIZED_MESSAGE = "Unauthorized"

_BEARER = re.compile(r"^Bearer\s+(\S+)$", re.IGNORECASE)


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


def _stage_arn(method_arn: str) -> str:
    """``methodArn`` から、ステージまでの ARN を取り出す。

    ``arn:aws:execute-api:<region>:<account>:<api>/<stage>/<METHOD>/<path>`` の形で、
    ``arn:aws:execute-api:<region>:<account>:<api>/<stage>`` を返す。
    """
    return "/".join(method_arn.split("/", 2)[:2])


def build_policy(method_arn: str) -> dict[str, Any]:
    """認証できた API_Client に、ステージのすべての経路を許可する IAM ポリシーを作る。

    IAM の Resource の ``*`` は ``/`` もまたぐので、``<stage>/*`` は、すべてのメソッドとパスに
    一致する。
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Action": "execute-api:Invoke",
                "Effect": "Allow",
                "Resource": [f"{_stage_arn(method_arn)}/*"],
            }
        ],
    }


def authorize(event: dict[str, Any], store: ApiClientLookup) -> dict[str, Any]:
    """認証を行い、応答を返す。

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
        "policyDocument": build_policy(event.get("methodArn", "")),
        "context": {
            "api_client_id": client.client_id,
            "retention_days": client.retention_days,
            "daily_job_limit": client.daily_job_limit,
        },
        "usageIdentifierKey": resolve_usage_identifier_key(client, event),
    }


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda のエントリーポイント。"""
    return authorize(event, _get_store())
