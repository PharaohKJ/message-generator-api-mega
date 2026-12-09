"""DynamoQuotaStore の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.infra.quota_store import DynamoQuotaStore, quota_partition_key, quota_sort_key

TABLE_NAME = "message-api-quota-test"
CLIENT = "client-a"
# 日本時間 2025-01-02 12:00
NOW = datetime(2025, 1, 2, 3, 0, 0, tzinfo=UTC)


@pytest.fixture
def quota_table() -> Iterator[Any]:
    """PK と SK だけを持つテーブルを作る。"""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        yield resource.Table(TABLE_NAME)


@pytest.fixture
def store(quota_table: Any) -> DynamoQuotaStore:
    return DynamoQuotaStore(quota_table)


def test_上限までは予約でき_次は拒否される(store: DynamoQuotaStore) -> None:
    for expected in (1, 2, 3):
        reservation = store.try_reserve(CLIENT, 3, now=NOW)
        assert reservation is not None
        assert reservation.count == expected
        assert reservation.date == "2025-01-02"
    assert store.try_reserve(CLIENT, 3, now=NOW) is None
    assert store.current_count(CLIENT, now=NOW) == 3


def test_日付をまたぐと別のカウンタになる(store: DynamoQuotaStore) -> None:
    before = datetime(2025, 1, 2, 14, 59, 59, tzinfo=UTC)
    after = datetime(2025, 1, 2, 15, 0, 0, tzinfo=UTC)
    assert store.try_reserve(CLIENT, 1, now=before) is not None
    assert store.try_reserve(CLIENT, 1, now=before) is None
    assert store.try_reserve(CLIENT, 1, now=after) is not None
    assert store.current_count(CLIENT, now=before) == 1
    assert store.current_count(CLIENT, now=after) == 1


def test_client_ごとに独立している(store: DynamoQuotaStore) -> None:
    assert store.try_reserve("a", 1, now=NOW) is not None
    assert store.try_reserve("a", 1, now=NOW) is None
    assert store.try_reserve("b", 1, now=NOW) is not None


def test_多数の同時予約でも上限を超えない(store: DynamoQuotaStore) -> None:
    limit = 5
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: store.try_reserve(CLIENT, limit, now=NOW), range(40)))
    assert sum(1 for r in results if r is not None) == limit
    assert store.current_count(CLIENT, now=NOW) == limit


def test_release_は数を戻し_0未満にはしない(store: DynamoQuotaStore) -> None:
    store.release(CLIENT, now_or_date=NOW)  # 項目がなくても何も起きない
    assert store.current_count(CLIENT, now=NOW) == 0
    reservation = store.try_reserve(CLIENT, 1, now=NOW)
    assert reservation is not None
    assert store.try_reserve(CLIENT, 1, now=NOW) is None
    store.release(CLIENT, now_or_date=reservation.date)
    assert store.current_count(CLIENT, now=NOW) == 0
    store.release(CLIENT, now_or_date=NOW)
    assert store.current_count(CLIENT, now=NOW) == 0
    assert store.try_reserve(CLIENT, 1, now=NOW) is not None


def test_ttl_が翌々日以降の値で入る(store: DynamoQuotaStore, quota_table: Any) -> None:
    store.try_reserve(CLIENT, 3, now=NOW)
    item = quota_table.get_item(
        Key={"PK": quota_partition_key(CLIENT), "SK": quota_sort_key("2025-01-02")}
    )["Item"]
    day_end = datetime(2025, 1, 2, 15, 0, 0, tzinfo=UTC)
    assert int(item["ttl"]) >= int((day_end + timedelta(days=1)).timestamp())
    assert int(item["count"]) == 1
