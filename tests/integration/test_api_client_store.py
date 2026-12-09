"""DynamoApiClientStore の結合テスト（moto）。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.domain.api_client import ApiClientConfig, hash_token
from message_api.infra.api_client_store import DynamoApiClientStore


@pytest.fixture
def store() -> Iterator[DynamoApiClientStore]:
    with mock_aws():
        resource: Any = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName="t",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": n, "AttributeType": "S"}
                for n in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": i,
                    "KeySchema": [
                        {"AttributeName": f"{i}PK", "KeyType": "HASH"},
                        {"AttributeName": f"{i}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for i in ("GSI1", "GSI2")
            ],
        )
        yield DynamoApiClientStore(resource.Table("t"))


CONFIG = ApiClientConfig(
    "client-a",
    allowed_operations=frozenset({"jobs:create", "jobs:read"}),
    retention_days=30,
    rate_limit_per_second=5,
    daily_job_limit=200,
    usage_identifier_key="key-a",
)


def test_put_and_get_client_round_trip(store: DynamoApiClientStore) -> None:
    store.put_client(CONFIG)
    assert store.get_client("client-a") == CONFIG
    assert store.get_client("missing") is None


def test_get_by_token_hash(store: DynamoApiClientStore) -> None:
    store.put_client(CONFIG)
    store.add_token("client-a", hash_token("t1"))
    found = store.get_by_token_hash(hash_token("t1"))
    assert found is not None
    assert found.client_id == "client-a"
    assert found.token_hashes == (hash_token("t1"),)
    assert store.get_by_token_hash(hash_token("unknown")) is None


def test_reissue_keeps_old_valid_until_revoked(store: DynamoApiClientStore) -> None:
    store.put_client(CONFIG)
    store.add_token("client-a", hash_token("old"))
    store.add_token("client-a", hash_token("new"))
    assert store.get_by_token_hash(hash_token("old")) is not None
    assert store.get_by_token_hash(hash_token("new")) is not None

    store.revoke_token("client-a", hash_token("old"))
    assert store.get_by_token_hash(hash_token("old")) is None
    remaining = store.get_by_token_hash(hash_token("new"))
    assert remaining is not None
    assert remaining.token_hashes == (hash_token("new"),)


def test_permission_change_is_reflected_and_keeps_tokens(store: DynamoApiClientStore) -> None:
    store.put_client(CONFIG)
    store.add_token("client-a", hash_token("t"))
    store.put_client(ApiClientConfig("client-a", usage_identifier_key="key-a"))
    found = store.get_by_token_hash(hash_token("t"))
    assert found is not None
    assert found.allowed_operations == frozenset()


def test_clients_are_isolated(store: DynamoApiClientStore) -> None:
    store.put_client(CONFIG)
    store.put_client(ApiClientConfig("client-b"))
    store.add_token("client-a", hash_token("a"))
    store.add_token("client-b", hash_token("b"))
    a = store.get_by_token_hash(hash_token("a"))
    b = store.get_by_token_hash(hash_token("b"))
    assert a is not None and a.client_id == "client-a"
    assert b is not None and b.client_id == "client-b"
