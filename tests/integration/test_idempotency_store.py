"""DynamoIdempotencyStore の結合テスト（moto の DynamoDB に対して実行する）。"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.domain.idempotency import IdemOutcome
from message_api.infra.idempotency_store import DynamoIdempotencyStore, idem_partition_key

TABLE_NAME = "message-api-test"
CLIENT = "client-a"
KEY = "key-1"
OP = "generate"
HASH = "hash-1"
T0 = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture
def table() -> Iterator[Any]:
    """cdk の data_stack と同じキーと GSI を持つテーブルを作る。"""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index,
                    "KeySchema": [
                        {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                        {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for index in ("GSI1", "GSI2")
            ],
        )
        yield resource.Table(TABLE_NAME)


@pytest.fixture
def store(table: Any) -> DynamoIdempotencyStore:
    return DynamoIdempotencyStore(table)


def start(store: DynamoIdempotencyStore, job_id: str = "job-1", *, now: datetime = T0) -> None:
    """初回の登録から Job の紐付けまでを行う。"""
    assert store.begin(CLIENT, KEY, OP, HASH, now=now).outcome is IdemOutcome.PROCEED
    store.attach_job(CLIENT, KEY, job_id, now=now)


def resend(store: DynamoIdempotencyStore, **kwargs: Any) -> Any:
    now = kwargs.pop("now", T0 + timedelta(minutes=1))
    return store.begin(CLIENT, KEY, kwargs.pop("op", OP), kwargs.pop("h", HASH), now=now, **kwargs)


def test_first_request_proceeds_and_stores_pending_record(
    store: DynamoIdempotencyStore, table: Any
) -> None:
    assert store.begin(CLIENT, KEY, OP, HASH, now=T0).outcome is IdemOutcome.PROCEED
    item = table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})["Item"]
    assert item["status"] == "pending"
    assert item["operation"] == OP
    assert item["request_hash"] == HASH
    assert int(item["ttl"]) > int((T0 + timedelta(hours=24)).timestamp())


def test_resend_before_job_attached_is_in_progress(store: DynamoIdempotencyStore) -> None:
    store.begin(CLIENT, KEY, OP, HASH, now=T0)
    assert resend(store).outcome is IdemOutcome.IN_PROGRESS


def test_resend_of_queued_job_is_in_progress(store: DynamoIdempotencyStore) -> None:
    start(store)
    decision = resend(store)
    assert (decision.outcome, decision.job_id, decision.status) == (
        IdemOutcome.IN_PROGRESS,
        "job-1",
        "queued",
    )


def test_resend_of_succeeded_job_replays(store: DynamoIdempotencyStore) -> None:
    start(store)
    store.record_result(CLIENT, KEY, "job-1", "succeeded")
    decision = resend(store)
    assert (decision.outcome, decision.job_id) == (IdemOutcome.REPLAY_SUCCEEDED, "job-1")


def test_resend_of_non_retryable_failure_replays_same_error(
    store: DynamoIdempotencyStore,
) -> None:
    start(store)
    store.record_result(
        CLIENT,
        KEY,
        "job-1",
        "failed",
        http_status=422,
        error_code="content_policy",
        retryable=False,
    )
    decision = resend(store)
    assert decision.outcome is IdemOutcome.REPLAY_FAILED
    assert (decision.job_id, decision.http_status, decision.error_code, decision.retryable) == (
        "job-1",
        422,
        "content_policy",
        False,
    )


def test_conflict_on_different_body_or_operation(store: DynamoIdempotencyStore) -> None:
    start(store)
    assert resend(store, h="other").outcome is IdemOutcome.CONFLICT
    assert resend(store, op="proofread").outcome is IdemOutcome.CONFLICT


def test_expired_record_is_treated_as_new_request(
    store: DynamoIdempotencyStore, table: Any
) -> None:
    start(store)
    store.record_result(CLIENT, KEY, "job-1", "succeeded")
    later = T0 + timedelta(hours=24)
    # 本文が違っても、期限切れなら conflict にならず新しい依頼になる
    assert resend(store, now=later, h="other").outcome is IdemOutcome.PROCEED
    item = table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})["Item"]
    assert item["request_hash"] == "other"
    assert item["status"] == "pending"
    assert "job_id" not in item


def test_record_just_inside_retention_is_still_matched(store: DynamoIdempotencyStore) -> None:
    start(store)
    store.record_result(CLIENT, KEY, "job-1", "succeeded")
    just_before = T0 + timedelta(hours=24) - timedelta(seconds=1)
    assert resend(store, now=just_before).outcome is IdemOutcome.REPLAY_SUCCEEDED


def test_retryable_failure_starts_new_attempt_without_extending_retention(
    store: DynamoIdempotencyStore, table: Any
) -> None:
    start(store)
    store.record_result(
        CLIENT,
        KEY,
        "job-1",
        "failed",
        http_status=503,
        error_code="model_unavailable",
        retryable=True,
    )
    retry_at = T0 + timedelta(hours=1)
    assert resend(store, now=retry_at).outcome is IdemOutcome.PROCEED
    # 新しい試行の引き受け後に来た再送は、処理中として扱う
    assert resend(store, now=retry_at).outcome is IdemOutcome.IN_PROGRESS
    store.attach_job(CLIENT, KEY, "job-2", now=retry_at)
    decision = resend(store, now=retry_at)
    assert (decision.outcome, decision.job_id) == (IdemOutcome.IN_PROGRESS, "job-2")
    item = table.get_item(Key={"PK": idem_partition_key(CLIENT, KEY), "SK": "IDEM"})["Item"]
    assert item["received_at"] == "2025-01-02T03:04:05.000000Z"
    assert "error_code" not in item
    # 保持期間の起点は最初の受信のまま
    assert resend(store, now=T0 + timedelta(hours=24)).outcome is IdemOutcome.PROCEED


def test_release_allows_key_to_be_reused(store: DynamoIdempotencyStore) -> None:
    store.begin(CLIENT, KEY, OP, HASH, now=T0)
    store.release(CLIENT, KEY)
    assert store.begin(CLIENT, KEY, OP, "other", now=T0).outcome is IdemOutcome.PROCEED


def test_clients_are_independent(store: DynamoIdempotencyStore) -> None:
    start(store)
    decision = store.begin("client-b", KEY, OP, "other", now=T0)
    assert decision.outcome is IdemOutcome.PROCEED


def test_concurrent_begin_creates_single_job(store: DynamoIdempotencyStore) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        decisions = list(pool.map(lambda _: store.begin(CLIENT, KEY, OP, HASH, now=T0), range(16)))
    outcomes = [d.outcome for d in decisions]
    assert outcomes.count(IdemOutcome.PROCEED) == 1
    assert outcomes.count(IdemOutcome.IN_PROGRESS) == 15


def test_deleted_job_returns_deleted(store: DynamoIdempotencyStore) -> None:
    start(store)
    store.record_result(CLIENT, KEY, "job-1", "succeeded")
    assert resend(store, is_job_deleted=lambda job_id: job_id == "job-1").outcome is (
        IdemOutcome.DELETED
    )


def test_invalid_key_is_rejected(store: DynamoIdempotencyStore) -> None:
    with pytest.raises(ValueError):
        store.begin(CLIENT, "", OP, HASH, now=T0)
