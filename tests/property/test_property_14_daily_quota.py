"""Property 14: 1 日あたりの作成数は境界で正しく拒否する。

**Validates: Requirements 22.4, 22.5**

1 日は日本時間（UTC+9）の暦日。作成前の数 n が上限 q 未満なら作成でき、q に達したら
429 daily_quota_exceeded で拒否する。作成した Generation_Job は succeeded か failed かを
問わず数に含める。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.domain.enums import ErrorCode
from message_api.domain.quota import (
    JST,
    decide_quota,
    jst_date,
    quota_exceeded_error,
    quota_reset_at,
)
from message_api.infra.quota_store import DynamoQuotaStore

TABLE_NAME = "message-api-quota-property-test"

# ストアのテストは moto を使うので、このファイルだけ例数を絞る。
STORE_SETTINGS = settings(max_examples=30, deadline=None)

# 範囲を限り、astimezone でのオーバーフローを避ける。
_offsets = st.builds(
    lambda minutes: timezone(timedelta(minutes=minutes)),
    st.integers(min_value=-23 * 60 - 59, max_value=23 * 60 + 59),
)
_aware_datetimes = st.datetimes(
    min_value=datetime(2000, 1, 1),
    max_value=datetime(2100, 1, 1),
    timezones=st.one_of(st.just(UTC), _offsets),
)


def _jst_midnight(now: datetime) -> datetime:
    """now を含む日本時間の暦日の 0 時 0 分。"""
    return now.astimezone(JST).replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.fixture(scope="module")
def quota_table() -> Iterator[Any]:
    """モジュール単位で moto のテーブルを 1 つ作る。"""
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


@pytest.fixture(scope="module")
def store(quota_table: Any) -> DynamoQuotaStore:
    return DynamoQuotaStore(quota_table)


def _new_client() -> str:
    """例ごとに一意な client_id。"""
    return f"client-{uuid.uuid4().hex}"


# ---------- 純粋な判定 ----------


@given(
    limit=st.integers(min_value=1, max_value=1_000_000),
    count=st.integers(min_value=0, max_value=2_000_000),
)
def test_decide_quota_は上限未満のときだけ許可する(limit: int, count: int) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    assert decide_quota(count, limit) is (count < limit)


@given(limit=st.integers(min_value=1, max_value=1_000_000))
def test_decide_quota_は上限の前後で切り替わる(limit: int) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    assert decide_quota(limit - 1, limit) is True
    assert decide_quota(limit, limit) is False
    assert decide_quota(limit + 1, limit) is False


# ---------- 日付 ----------


@given(now=_aware_datetimes)
def test_jst_date_は日本時間の暦日を返す(now: datetime) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    expected = (now.astimezone(UTC) + timedelta(hours=9)).date().isoformat()
    assert jst_date(now) == expected


@given(day=st.dates(min_value=datetime(2000, 1, 1).date(), max_value=datetime(2099, 12, 31).date()))
def test_jst_date_は_UTC_15時で日付が変わる(day: Any) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    boundary = datetime(day.year, day.month, day.day, 15, 0, 0, tzinfo=UTC)
    before = boundary - timedelta(seconds=1)  # UTC 14:59:59
    assert jst_date(before) == day.isoformat()
    assert jst_date(boundary) == (day + timedelta(days=1)).isoformat()
    assert jst_date(before) != jst_date(boundary)


@given(now=_aware_datetimes)
def test_quota_reset_at_は翌日の日本時間0時(now: datetime) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    reset = quota_reset_at(now)
    assert reset.tzinfo is not None
    assert reset.utcoffset() == timedelta(hours=9)
    assert (reset.hour, reset.minute, reset.second, reset.microsecond) == (0, 0, 0, 0)
    assert reset == _jst_midnight(now) + timedelta(days=1)
    assert reset > now
    assert reset - now <= timedelta(hours=24)
    # リセット日時の日付は、now の日本時間の日付の翌日
    assert jst_date(reset) == (_jst_midnight(now) + timedelta(days=1)).date().isoformat()


@given(
    now=_aware_datetimes, offset=st.timedeltas(min_value=timedelta(0), max_value=timedelta(days=1))
)
def test_同じ日本時間の日の中ではリセット日時が同じ(now: datetime, offset: timedelta) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    start = _jst_midnight(now)
    other = start + offset
    if other >= start + timedelta(days=1):
        other = start + timedelta(days=1) - timedelta(microseconds=1)
    assert jst_date(other) == jst_date(now)
    assert quota_reset_at(other) == quota_reset_at(now)


@given(
    naive=st.datetimes(min_value=datetime(2000, 1, 1), max_value=datetime(2100, 1, 1)),
)
def test_タイムゾーンなしは_ValueError(naive: datetime) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    with pytest.raises(ValueError):
        jst_date(naive)
    with pytest.raises(ValueError):
        quota_reset_at(naive)


# ---------- エラー ----------


@given(now=_aware_datetimes)
def test_上限超過のエラーは_429_で_リセット日時を持つ(now: datetime) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    reset = quota_reset_at(now)
    error = quota_exceeded_error(reset)
    assert error.http_status == 429
    assert error.error.error_code is ErrorCode.DAILY_QUOTA_EXCEEDED
    assert error.error.error_code.value == "daily_quota_exceeded"
    assert error.error.retryable is False
    assert error.quota_reset_at == reset
    assert error.quota_reset_at is not None
    # タイムゾーン付きの ISO 8601 で、元の日時に戻せる
    text = error.quota_reset_at.isoformat()
    assert text.endswith("+09:00")
    assert datetime.fromisoformat(text) == reset


# ---------- ストア ----------


@STORE_SETTINGS
@given(limit=st.integers(min_value=1, max_value=8), now=_aware_datetimes, extra=st.integers(1, 3))
def test_上限回までは成功し_それ以降は拒否され_数は上限を超えない(
    store: DynamoQuotaStore, limit: int, now: datetime, extra: int
) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    client = _new_client()
    for expected in range(1, limit + 1):
        reservation = store.try_reserve(client, limit, now=now)
        assert reservation is not None
        assert reservation.count == expected
        assert reservation.date == jst_date(now)
    for _ in range(extra):
        assert store.try_reserve(client, limit, now=now) is None
        assert store.current_count(client, now=now) == limit


@STORE_SETTINGS
@given(limit=st.integers(min_value=1, max_value=6), now=_aware_datetimes)
def test_release_の後は_1_回分だけ再び予約できる(
    store: DynamoQuotaStore, limit: int, now: datetime
) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    client = _new_client()
    last = None
    for _ in range(limit):
        last = store.try_reserve(client, limit, now=now)
    assert last is not None
    assert store.try_reserve(client, limit, now=now) is None

    store.release(client, now_or_date=last.date)
    assert store.current_count(client, now=now) == limit - 1
    again = store.try_reserve(client, limit, now=now)
    assert again is not None
    assert again.count == limit
    assert store.try_reserve(client, limit, now=now) is None


@STORE_SETTINGS
@given(limit=st.integers(min_value=1, max_value=6), now=_aware_datetimes)
def test_日本時間の日付をまたぐと別のカウンタになる(
    store: DynamoQuotaStore, limit: int, now: datetime
) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    client = _new_client()
    for _ in range(limit):
        assert store.try_reserve(client, limit, now=now) is not None
    assert store.try_reserve(client, limit, now=now) is None

    # リセット日時ちょうどから翌日のカウンタになる
    next_day = quota_reset_at(now)
    assert jst_date(next_day) != jst_date(now)
    reservation = store.try_reserve(client, limit, now=next_day)
    assert reservation is not None
    assert reservation.count == 1
    # 前日のカウンタは変わらない
    assert store.current_count(client, now=now) == limit


@STORE_SETTINGS
@given(limit=st.integers(min_value=1, max_value=6), now=_aware_datetimes)
def test_client_ごとに独立している(store: DynamoQuotaStore, limit: int, now: datetime) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**
    """
    client_a = _new_client()
    client_b = _new_client()
    for _ in range(limit):
        assert store.try_reserve(client_a, limit, now=now) is not None
    assert store.try_reserve(client_a, limit, now=now) is None
    # 別の client_id は影響を受けない
    first_b = store.try_reserve(client_b, limit, now=now)
    assert first_b is not None
    assert first_b.count == 1
    assert store.current_count(client_a, now=now) == limit


@STORE_SETTINGS
@given(
    limit=st.integers(min_value=1, max_value=6),
    now=_aware_datetimes,
    statuses=st.lists(st.sampled_from(["succeeded", "failed"]), min_size=1, max_size=6),
)
def test_作成した_Job_は_succeeded_でも_failed_でも数に含まれる(
    store: DynamoQuotaStore, limit: int, now: datetime, statuses: list[str]
) -> None:
    """Property 14: 1 日あたりの作成数は境界で正しく拒否する。

    **Validates: Requirements 22.4, 22.5**

    Job が最終状態になっても release は呼ばない。数は減らず、上限までの残りも増えない。
    """
    client = _new_client()
    created = 0
    for _ in statuses:
        reservation = store.try_reserve(client, limit, now=now)
        if reservation is None:
            break
        created += 1
        # Job の最終状態（succeeded か failed）は数に影響しない。
        assert store.current_count(client, now=now) == created
    assert store.current_count(client, now=now) == min(len(statuses), limit)
    # 数え直しても減らない
    assert store.current_count(client, now=now) == created
