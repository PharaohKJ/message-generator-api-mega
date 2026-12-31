"""Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

**Validates: Requirements 15.3, 15.4, 15.5, 15.7**

純粋な判定（request_fingerprint と decide）は moto なしで多数の例を試す。
ストア（DynamoIdempotencyStore）を通す検証は moto で行い、例ごとに一意な
client_id と key を使う。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.domain.idempotency import (
    RETENTION,
    IdemOutcome,
    IdemRecord,
    decide,
    request_fingerprint,
)
from message_api.infra.idempotency_store import DynamoIdempotencyStore

TABLE_NAME = "message-api-property-05"
T0 = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)

# --- 戦略 ---

operations = st.sampled_from(["generate", "proofread", "improve"])
json_scalars = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-1000, max_value=1000),
    st.text(max_size=20),
)
bodies = st.dictionaries(
    st.text(min_size=1, max_size=8).filter(lambda k: k != "idempotency_key"),
    json_scalars,
    min_size=1,
    max_size=6,
)
keys = st.text(min_size=1, max_size=40)
# 最初の受信後に 1 分〜24 時間未満が経過した時刻（保持期間内）
inside_offsets = st.timedeltas(
    min_value=timedelta(seconds=1), max_value=RETENTION - timedelta(seconds=1)
)
# 保持期間の外（24 時間以上後）
outside_offsets = st.timedeltas(min_value=RETENTION, max_value=timedelta(days=30))

# 最初の結果の状態: (status, http_status, error_code, retryable)
non_retryable_failure = st.tuples(
    st.just("failed"),
    st.sampled_from([400, 422, 500]),
    st.sampled_from(["content_policy", "invalid_input", "internal_error"]),
    st.just(False),
)
first_results = st.one_of(
    st.just(("succeeded", None, None, None)),
    st.just(("queued", None, None, None)),
    st.just(("processing", None, None, None)),
    non_retryable_failure,
)


def shuffled(body: dict[str, Any], seed: int) -> dict[str, Any]:
    """項目の並び順だけを変えた同じ本文を返す。"""
    items = list(body.items())
    if items:
        shift = seed % len(items)
        items = items[shift:] + items[:shift]
    return dict(reversed(items)) if seed % 2 else dict(items)


def make_record(result: tuple[Any, ...], operation: str, request_hash: str) -> IdemRecord:
    status, http_status, error_code, retryable = result
    return IdemRecord(
        operation=operation,
        request_hash=request_hash,
        received_at=T0,
        status=status,
        job_id="job-1",
        http_status=http_status,
        error_code=error_code,
        retryable=retryable,
    )


# --- 純粋な判定 ---


@given(operation=operations, body=bodies, seed=st.integers(min_value=0, max_value=100))
def test_fingerprint_ignores_order_whitespace_and_key(
    operation: str, body: dict[str, Any], seed: int
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    項目の並び順と JSON の空白だけの違い、本文中の Idempotency_Key は指紋に影響しない。
    """
    base = request_fingerprint(operation, body)
    assert request_fingerprint(operation, shuffled(body, seed)) == base
    # 空白を多く含む JSON 文字列として送られた本文も、解釈すると同じ本文になる
    pretty = json.loads(json.dumps(body, indent=4, ensure_ascii=False))
    assert request_fingerprint(operation, pretty) == base
    assert request_fingerprint(operation, {**body, "idempotency_key": "k-1"}) == base
    assert request_fingerprint(operation, {**body, "idempotency_key": "k-2"}) == base


@given(
    operation=operations,
    other_operation=operations,
    body=bodies,
    field_index=st.integers(min_value=0, max_value=5),
    new_value=json_scalars,
)
def test_fingerprint_differs_on_any_change(
    operation: str,
    other_operation: str,
    body: dict[str, Any],
    field_index: int,
    new_value: Any,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    1 項目でも値が違う、項目が増える、または操作の種類が違えば指紋が変わる。
    """
    name = list(body)[field_index % len(body)]
    if new_value != body[name] or type(new_value) is not type(body[name]):
        changed = {**body, name: new_value}
        assert request_fingerprint(operation, changed) != request_fingerprint(operation, body)
    assert request_fingerprint(operation, {**body, "extra_field_x": 1}) != request_fingerprint(
        operation, body
    )
    if other_operation != operation:
        assert request_fingerprint(other_operation, body) != request_fingerprint(operation, body)


@given(
    result=first_results,
    operation=operations,
    body=bodies,
    offset=inside_offsets,
    repeats=st.integers(min_value=1, max_value=4),
)
def test_decide_resend_follows_first_result(
    result: tuple[Any, ...], operation: str, body: dict[str, Any], offset: timedelta, repeats: int
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.3, 15.4, 15.5
    保持期間内の同じ本文の再送は PROCEED にならず、最初の結果の状態で応答が決まる。
    何回繰り返しても同じ判定になる。
    """
    record = make_record(result, operation, request_fingerprint(operation, body))
    status, http_status, error_code, _ = result
    first = decide(
        record, operation, request_fingerprint(operation, body), T0 + offset, lambda _: False
    )
    for _ in range(repeats):
        again = decide(
            record,
            operation,
            request_fingerprint(operation, shuffled(body, 3)),
            T0 + offset,
            lambda _: False,
        )
        assert again == first
    assert first.outcome is not IdemOutcome.PROCEED
    assert first.job_id == "job-1"
    if status == "succeeded":
        assert first.outcome is IdemOutcome.REPLAY_SUCCEEDED
    elif status == "failed":
        assert first.outcome is IdemOutcome.REPLAY_FAILED
        assert (first.http_status, first.error_code, first.retryable) == (
            http_status,
            error_code,
            False,
        )
    else:
        assert first.outcome is IdemOutcome.IN_PROGRESS
        assert first.status == status


@given(
    operation=operations,
    other_operation=operations,
    body=bodies,
    other_body=bodies,
    result=first_results,
    offset=inside_offsets,
)
def test_decide_conflict_on_different_body_or_operation(
    operation: str,
    other_operation: str,
    body: dict[str, Any],
    other_body: dict[str, Any],
    result: tuple[Any, ...],
    offset: timedelta,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    保持期間内に、本文または操作の種類が違えば、最初の結果の状態によらず CONFLICT。
    """
    first_hash = request_fingerprint(operation, body)
    new_hash = request_fingerprint(other_operation, other_body)
    record = make_record(result, operation, first_hash)
    decision = decide(record, other_operation, new_hash, T0 + offset, lambda _: False)
    if new_hash == first_hash and other_operation == operation:
        assert decision.outcome is not IdemOutcome.CONFLICT
    else:
        assert decision.outcome is IdemOutcome.CONFLICT


@given(
    operation=operations,
    body=bodies,
    other_body=bodies,
    result=first_results,
    offset=outside_offsets,
)
def test_decide_outside_retention_is_new_request(
    operation: str,
    body: dict[str, Any],
    other_body: dict[str, Any],
    result: tuple[Any, ...],
    offset: timedelta,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    保持期間（24 時間）の外では、本文が違っても CONFLICT にならず新規として処理される。
    """
    record = make_record(result, operation, request_fingerprint(operation, body))
    decision = decide(
        record, operation, request_fingerprint(operation, other_body), T0 + offset, lambda _: False
    )
    assert decision.outcome is IdemOutcome.PROCEED


@given(
    operation=operations,
    body=bodies,
    status=st.sampled_from(["succeeded", "queued", "processing", "failed"]),
    offset=inside_offsets,
)
def test_decide_retryable_failure_proceeds(
    operation: str, body: dict[str, Any], status: str, offset: timedelta
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.3, 15.4
    retryable=true の failed だけが、新しい試行として PROCEED になる。
    """
    request_hash = request_fingerprint(operation, body)
    retryable = status == "failed"
    record = make_record(
        (
            status,
            503 if retryable else None,
            "model_unavailable" if retryable else None,
            retryable or None,
        ),
        operation,
        request_hash,
    )
    decision = decide(record, operation, request_hash, T0 + offset, lambda _: False)
    assert (decision.outcome is IdemOutcome.PROCEED) == retryable


# --- ストア（moto） ---


@pytest.fixture(scope="module")
def store() -> Iterator[DynamoIdempotencyStore]:
    """cdk の data_stack と同じキーと GSI を持つテーブルを 1 つ作る。"""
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
        yield DynamoIdempotencyStore(resource.Table(TABLE_NAME))


def unique() -> str:
    return uuid.uuid4().hex


def first_request(
    store: DynamoIdempotencyStore,
    client: str,
    key: str,
    operation: str,
    request_hash: str,
    result: tuple[Any, ...] | None,
) -> None:
    """初回の登録、Job の紐付け、最初の結果の記録までを行う。"""
    assert store.begin(client, key, operation, request_hash, now=T0).outcome is IdemOutcome.PROCEED
    store.attach_job(client, key, "job-1", now=T0)
    if result is not None and result[0] != "queued":
        status, http_status, error_code, retryable = result
        store.record_result(
            client,
            key,
            "job-1",
            status,
            http_status=http_status,
            error_code=error_code,
            retryable=retryable,
        )


@settings(max_examples=50, deadline=None)
@given(
    result=first_results,
    operation=operations,
    body=bodies,
    key=keys,
    offset=inside_offsets,
    repeats=st.integers(min_value=2, max_value=4),
)
def test_store_resend_is_idempotent(
    store: DynamoIdempotencyStore,
    result: tuple[Any, ...],
    operation: str,
    body: dict[str, Any],
    key: str,
    offset: timedelta,
    repeats: int,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.3, 15.4, 15.5, 15.7
    最初の結果に応じた応答が返り、再送を繰り返しても応答は同じで、PROCEED は最初だけ。
    """
    client = unique()
    request_hash = request_fingerprint(operation, body)
    first_request(store, client, key, operation, request_hash, result)
    decisions = [
        store.begin(
            client,
            key,
            operation,
            request_fingerprint(operation, shuffled(body, i)),
            now=T0 + offset,
        )
        for i in range(repeats)
    ]
    assert all(d == decisions[0] for d in decisions)
    assert decisions[0].outcome is not IdemOutcome.PROCEED
    assert decisions[0].job_id == "job-1"
    status, http_status, error_code, _ = result
    if status == "succeeded":
        assert decisions[0].outcome is IdemOutcome.REPLAY_SUCCEEDED
    elif status == "failed":
        assert decisions[0].outcome is IdemOutcome.REPLAY_FAILED
        assert (decisions[0].http_status, decisions[0].error_code) == (http_status, error_code)
    else:
        assert decisions[0].outcome is IdemOutcome.IN_PROGRESS
        assert decisions[0].status == status


@settings(max_examples=50, deadline=None)
@given(
    operation=operations,
    other_operation=operations,
    body=bodies,
    other_body=bodies,
    result=first_results,
    key=keys,
)
def test_store_conflict_and_no_state_change(
    store: DynamoIdempotencyStore,
    operation: str,
    other_operation: str,
    body: dict[str, Any],
    other_body: dict[str, Any],
    result: tuple[Any, ...],
    key: str,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    同じ key で本文または操作の種類が違えば CONFLICT で、その後の同じ本文の再送の結果は変わらない。
    """
    client = unique()
    first_hash = request_fingerprint(operation, body)
    other_hash = request_fingerprint(other_operation, other_body)
    first_request(store, client, key, operation, first_hash, result)
    before = store.begin(client, key, operation, first_hash, now=T0 + timedelta(minutes=1))
    conflict = store.begin(client, key, other_operation, other_hash, now=T0 + timedelta(minutes=2))
    if (operation, first_hash) == (other_operation, other_hash):
        assert conflict == before
    else:
        assert conflict.outcome is IdemOutcome.CONFLICT
    assert store.begin(client, key, operation, first_hash, now=T0 + timedelta(minutes=3)) == before


@settings(max_examples=50, deadline=None)
@given(
    operation=operations,
    body=bodies,
    other_body=bodies,
    key=keys,
    inside=inside_offsets,
    outside=outside_offsets,
)
def test_store_retention_not_extended_by_resend(
    store: DynamoIdempotencyStore,
    operation: str,
    body: dict[str, Any],
    other_body: dict[str, Any],
    key: str,
    inside: timedelta,
    outside: timedelta,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    保持期間内の再送で期間は延びず、24 時間以上後は本文が違っても新規として処理される。
    """
    client = unique()
    request_hash = request_fingerprint(operation, body)
    first_request(store, client, key, operation, request_hash, ("succeeded", None, None, None))
    resent = store.begin(client, key, operation, request_hash, now=T0 + inside)
    assert resent.outcome is IdemOutcome.REPLAY_SUCCEEDED
    other_hash = request_fingerprint(operation, other_body)
    assert store.begin(client, key, operation, other_hash, now=T0 + outside).outcome is (
        IdemOutcome.PROCEED
    )


@settings(max_examples=50, deadline=None)
@given(operation=operations, body=bodies, key=keys, offset=inside_offsets)
def test_store_retryable_failure_starts_single_new_attempt(
    store: DynamoIdempotencyStore,
    operation: str,
    body: dict[str, Any],
    key: str,
    offset: timedelta,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.3, 15.4
    retryable=true の failed の後の再送は PROCEED を 1 回だけ返し、以後は新しい Job に対応付く。
    """
    client = unique()
    request_hash = request_fingerprint(operation, body)
    first_request(
        store, client, key, operation, request_hash, ("failed", 503, "model_unavailable", True)
    )
    now = T0 + offset
    assert store.begin(client, key, operation, request_hash, now=now).outcome is IdemOutcome.PROCEED
    assert store.begin(client, key, operation, request_hash, now=now).outcome is (
        IdemOutcome.IN_PROGRESS
    )
    store.attach_job(client, key, "job-2", now=now)
    decision = store.begin(client, key, operation, request_hash, now=now)
    assert (decision.outcome, decision.job_id) == (IdemOutcome.IN_PROGRESS, "job-2")


@settings(max_examples=50, deadline=None)
@given(operation=operations, body=bodies, key=keys, result=first_results)
def test_store_clients_are_independent(
    store: DynamoIdempotencyStore,
    operation: str,
    body: dict[str, Any],
    key: str,
    result: tuple[Any, ...],
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.7
    別の API_Client が同じ key を使っても照合されず、本文が違っても新規になる。
    """
    client_a, client_b = unique(), unique()
    first_request(store, client_a, key, operation, request_fingerprint(operation, body), result)
    other_hash = request_fingerprint(operation, {**body, "extra_field_x": 1})
    decision = store.begin(client_b, key, operation, other_hash, now=T0 + timedelta(minutes=1))
    assert decision.outcome is IdemOutcome.PROCEED


@settings(max_examples=50, deadline=None)
@given(
    operation=operations,
    body=bodies,
    key=keys,
    threads=st.integers(min_value=2, max_value=12),
)
def test_store_concurrent_begin_has_single_proceed(
    store: DynamoIdempotencyStore,
    operation: str,
    body: dict[str, Any],
    key: str,
    threads: int,
) -> None:
    """Property 5: 冪等性 — 同じ鍵と本文の再送は結果を変えない

    Validates: Requirements 15.3, 15.7
    同じ key で同時に到着しても PROCEED は 1 つだけで、残りは処理中になる。
    """
    client = unique()
    request_hash = request_fingerprint(operation, body)
    with ThreadPoolExecutor(max_workers=threads) as pool:
        decisions = list(
            pool.map(
                lambda _: store.begin(client, key, operation, request_hash, now=T0),
                range(threads),
            )
        )
    outcomes = [d.outcome for d in decisions]
    assert outcomes.count(IdemOutcome.PROCEED) == 1
    assert outcomes.count(IdemOutcome.IN_PROGRESS) == threads - 1


@given(
    body=st.dictionaries(st.text(min_size=1, max_size=5), st.integers(), max_size=4),
    project_a=st.text(min_size=1, max_size=10),
    project_b=st.text(min_size=1, max_size=10),
)
def test_fingerprint_differs_when_the_project_differs(body, project_a, project_b) -> None:
    """Property 5: 生成の指紋は Project を含む。同じキーでも別の Project への依頼は衝突になる。
    **Validates: Requirements 15.7**
    """
    first = request_fingerprint("create_generation_job", {"project_id": project_a, **body})
    second = request_fingerprint("create_generation_job", {"project_id": project_b, **body})
    assert (first == second) is (project_a == project_b)
