"""日次上限で 429 にしたときの Idempotency_Key の扱い（要件 22.6）。

Idempotency の判定（``begin``）で新しい試行と決まった後（``Idempotency-Key`` がなければ
判定なしで）、Job を作る直前に呼ぶ。
1 日あたりの上限に達していれば、Job を作らずに Idempotency_Key の記録を消してから
``daily_quota_exceeded`` の 429（ApiError）を送出する。キーを残さないので、同じキーで
後から送られたリクエストは初めて受信したものとして処理される。

1 秒あたりの上限による 429 は API Gateway が Message_API の処理の前に返すため、
Idempotency_Key の記録はそもそも作られない。
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from message_api.domain.quota import quota_exceeded_error, quota_reset_at


class _QuotaStore(Protocol):
    def try_reserve(self, client_id: str, limit: int, *, now: datetime) -> object | None: ...


class _IdempotencyStore(Protocol):
    def release(self, client_id: str, key: str) -> None: ...


def reserve_or_reject(
    quota: _QuotaStore,
    idempotency: _IdempotencyStore,
    *,
    client_id: str,
    idempotency_key: str | None,
    daily_job_limit: int,
    now: datetime,
) -> object:
    """作成数を予約して返す。上限に達していれば、キーを保持せずに 429 を送出する。"""
    reservation = quota.try_reserve(client_id, daily_job_limit, now=now)
    if reservation is None:
        if idempotency_key is not None:
            idempotency.release(client_id, idempotency_key)
        raise quota_exceeded_error(quota_reset_at(now))
    return reservation
