"""API_Client 設定の DynamoDB ストア。

キー設計（単一テーブル）:

- 設定: PK=``CLIENT#<client_id>``、SK=``PROFILE``
- 認証情報（トークンごとに 1 アイテム）: PK=``CLIENT#<client_id>``、SK=``TOKEN#<sha256 hex>``、
  GSI1PK=``TOKEN#<sha256 hex>``、GSI1SK=``TOKEN``

トークンごとにアイテムを分けるので、再発行で新旧を同時に有効にでき（要件 1.8）、
失効はそのアイテムの削除で行う。Job や Candidate の PK は ``CLIENT#<id>#OWNER#...`` で、
ここの PK（``CLIENT#<id>``）とは一致しない。
"""

from __future__ import annotations

from typing import Any

from boto3.dynamodb.conditions import Key

from message_api.domain.api_client import ApiClientConfig
from message_api.infra.keys import GSI1_NAME

PROFILE_SK = "PROFILE"
TOKEN_SK_PREFIX = "TOKEN#"
TOKEN_GSI1PK_PREFIX = "TOKEN#"
TOKEN_GSI1SK = "TOKEN"


def client_partition_key(client_id: str) -> str:
    return f"CLIENT#{client_id}"


def token_sort_key(token_hash: str) -> str:
    return f"{TOKEN_SK_PREFIX}{token_hash}"


def token_gsi1_pk(token_hash: str) -> str:
    return f"{TOKEN_GSI1PK_PREFIX}{token_hash}"


class DynamoApiClientStore:
    """``table`` は boto3 の Table リソース。"""

    def __init__(self, table: Any) -> None:
        self._table = table

    def get_by_token_hash(self, token_hash: str) -> ApiClientConfig | None:
        """トークンのハッシュから API_Client を引く。登録なし・失効なら None。"""
        response = self._table.query(
            IndexName=GSI1_NAME,
            KeyConditionExpression=Key("GSI1PK").eq(token_gsi1_pk(token_hash))
            & Key("GSI1SK").eq(TOKEN_GSI1SK),
            Limit=1,
        )
        items = response.get("Items", [])
        if not items:
            return None
        return self.get_client(items[0]["client_id"])

    def get_client(self, client_id: str) -> ApiClientConfig | None:
        """設定と有効なトークンのハッシュをまとめて読む。設定がなければ None。"""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(client_partition_key(client_id)),
            "ConsistentRead": True,
        }
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        profile = next((i for i in items if i["SK"] == PROFILE_SK), None)
        if profile is None:
            return None
        hashes = tuple(
            sorted(
                i["SK"][len(TOKEN_SK_PREFIX) :]
                for i in items
                if i["SK"].startswith(TOKEN_SK_PREFIX)
            )
        )
        return ApiClientConfig(
            client_id=client_id,
            allowed_operations=frozenset(profile.get("allowed_operations", [])),
            retention_days=int(profile["retention_days"]),
            rate_limit_per_second=int(profile["rate_limit_per_second"]),
            daily_job_limit=int(profile["daily_job_limit"]),
            usage_identifier_key=profile.get("usage_identifier_key", ""),
            token_hashes=hashes,
        )

    def put_client(self, config: ApiClientConfig) -> None:
        """設定を保存する。トークンは変更しない（``add_token`` と ``revoke_token`` で扱う）。"""
        self._table.put_item(
            Item={
                "PK": client_partition_key(config.client_id),
                "SK": PROFILE_SK,
                "client_id": config.client_id,
                "allowed_operations": sorted(config.allowed_operations),
                "retention_days": config.retention_days,
                "rate_limit_per_second": config.rate_limit_per_second,
                "daily_job_limit": config.daily_job_limit,
                "usage_identifier_key": config.usage_identifier_key,
            }
        )

    def add_token(self, client_id: str, token_hash: str) -> None:
        """認証情報を追加する（再発行）。既存の認証情報は有効のまま残る。"""
        self._table.put_item(
            Item={
                "PK": client_partition_key(client_id),
                "SK": token_sort_key(token_hash),
                "GSI1PK": token_gsi1_pk(token_hash),
                "GSI1SK": TOKEN_GSI1SK,
                "client_id": client_id,
            }
        )

    def revoke_token(self, client_id: str, token_hash: str) -> None:
        """認証情報を失効させる（アイテムを削除する）。なくてもエラーにしない。"""
        self._table.delete_item(
            Key={"PK": client_partition_key(client_id), "SK": token_sort_key(token_hash)}
        )
