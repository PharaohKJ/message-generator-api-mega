"""日次カウンタの純粋な判定のテスト（要件 22.4、22.5）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from message_api.domain.enums import ErrorCode
from message_api.domain.quota import (
    JST,
    decide_quota,
    jst_date,
    quota_exceeded_error,
    quota_reset_at,
)


def test_jst_date_は_UTC_15時で日付が変わる() -> None:
    assert jst_date(datetime(2025, 1, 1, 14, 59, 59, tzinfo=UTC)) == "2025-01-01"
    assert jst_date(datetime(2025, 1, 1, 15, 0, 0, tzinfo=UTC)) == "2025-01-02"


def test_jst_date_は日本時間の_0時と23時59分59秒で同じ日() -> None:
    assert jst_date(datetime(2025, 3, 5, 0, 0, 0, tzinfo=JST)) == "2025-03-05"
    assert jst_date(datetime(2025, 3, 5, 23, 59, 59, tzinfo=JST)) == "2025-03-05"


def test_jst_date_はタイムゾーンなしを拒否する() -> None:
    with pytest.raises(ValueError):
        jst_date(datetime(2025, 1, 1, 0, 0, 0))


def test_quota_reset_at_は翌日の日本時間0時() -> None:
    reset = quota_reset_at(datetime(2025, 1, 1, 14, 59, 59, tzinfo=UTC))
    assert reset == datetime(2025, 1, 2, 0, 0, 0, tzinfo=JST)
    assert reset.utcoffset() == timedelta(hours=9)
    # ちょうど境界の時刻では、次の日のリセットになる
    assert quota_reset_at(datetime(2025, 1, 1, 15, 0, 0, tzinfo=UTC)) == datetime(
        2025, 1, 3, 0, 0, 0, tzinfo=JST
    )


def test_quota_reset_at_は月末をまたぐ() -> None:
    assert quota_reset_at(datetime(2025, 12, 31, 12, 0, tzinfo=JST)) == datetime(
        2026, 1, 1, 0, 0, tzinfo=JST
    )


def test_decide_quota_の境界() -> None:
    assert decide_quota(0, 3) is True
    assert decide_quota(2, 3) is True
    assert decide_quota(3, 3) is False
    assert decide_quota(4, 3) is False


def test_quota_exceeded_error_の形() -> None:
    reset = datetime(2025, 1, 2, 0, 0, tzinfo=JST)
    error = quota_exceeded_error(reset)
    assert error.http_status == 429
    assert error.error.error_code is ErrorCode.DAILY_QUOTA_EXCEEDED
    assert error.error.retryable is False
    assert error.quota_reset_at == reset
    assert error.quota_reset_at is not None
    assert error.quota_reset_at.isoformat() == "2025-01-02T00:00:00+09:00"


def test_quota_exceeded_error_はタイムゾーンなしを拒否する() -> None:
    with pytest.raises(ValueError):
        quota_exceeded_error(datetime(2025, 1, 2))
