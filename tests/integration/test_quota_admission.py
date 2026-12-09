"""429 で拒否したリクエストの Idempotency_Key を保持しないことの結合テスト（要件 22.6）。"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.app.quota_admission import reserve_or_reject
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError
from message_api.domain.idempotency import IdemOutcome
from message_api.infra.idempotency_store import DynamoIdempotencyStore, idem_partition_key
from message_api.infra.quota_store import DynamoQuotaStore

CLIENT = "client-a"
KEY = "key-1"
OP = "generate"
HASH = "hash-1"
NOW = datetime(2025, 1, 2, 3, 0, 0, tzinfo=UTC)


@pytest.fixture
def table() -> Iterator[Any]:
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName="message-api-admission-test",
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
        yield resource.Table("message-api-admission-test")


def test_上限で拒否したらキーを保持せず_同じキーを初回として扱う(table: Any) -> None:
    quota = DynamoQuotaStore(table)
    idem = DynamoIdempotencyStore(table)
    assert quota.try_reserve(CLIENT, 1, now=NOW) is not None  # 上限に達した状態にする

    assert idem.begin(CLIENT, KEY, OP, HASH, now=NOW).outcome is IdemOutcome.PROCEED
    with pytest.raises(ApiError) as raised:
        reserve_or_reject(
            quota, idem, client_id=CLIENT, idempotency_key=KEY, daily_job_limit=1, now=NOW
        )

    assert raised.value.error.error_code is ErrorCode.DAILY_QUOTA_EXCEEDED
    assert raised.value.http_status == 429
    assert "Item" not in table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})
    assert quota.current_count(CLIENT, now=NOW) == 1  # 拒否で数は増えない
    # 本文が違っても、初めて受信したリクエストとして処理される（409 にならない）
    assert idem.begin(CLIENT, KEY, OP, "other", now=NOW).outcome is IdemOutcome.PROCEED


def test_上限未満なら予約してキーを残す(table: Any) -> None:
    quota = DynamoQuotaStore(table)
    idem = DynamoIdempotencyStore(table)
    idem.begin(CLIENT, KEY, OP, HASH, now=NOW)

    reservation = reserve_or_reject(
        quota, idem, client_id=CLIENT, idempotency_key=KEY, daily_job_limit=1, now=NOW
    )

    assert reservation is not None
    assert "Item" in table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})
