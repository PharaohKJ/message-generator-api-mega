"""1 日あたりの作成数の上限（Daily_Job_Limit）の判定（要件 22.2、22.4、22.5）。

AWS に依存しない純粋な関数だけを置く。1 日は日本時間（UTC+9）の 0 時 0 分から
翌日の 0 時 0 分の直前までで、数えるのは Generation_Job の作成数（succeeded と failed を含む）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from message_api.domain.enums import ErrorCode
from message_api.domain.errors import ApiError, build_error

# 日本時間（UTC+9）。夏時間はないので固定オフセットで足りる。
JST = timezone(timedelta(hours=9))


def _to_jst(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("日時にはタイムゾーンが必要です")
    return now.astimezone(JST)


def jst_date(now: datetime) -> str:
    """日本時間の暦日を ``YYYY-MM-DD`` で返す（要件 22.5）。

    タイムゾーンのない日時は ValueError。
    """
    return _to_jst(now).strftime("%Y-%m-%d")


def quota_reset_at(now: datetime) -> datetime:
    """上限がリセットされる日時（翌日の日本時間 0 時 0 分、タイムゾーン付き）を返す。"""
    local = _to_jst(now)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight + timedelta(days=1)


@dataclass(frozen=True)
class QuotaDecision:
    """上限の判定結果。"""

    allowed: bool
    count: int
    limit: int
    reset_at: datetime


def decide_quota(count_before: int, limit: int) -> bool:
    """作成前の数が上限に達していなければ True（作成できる）を返す（要件 22.4）。

    n < q なら作成でき、n が q に達したら拒否する。
    """
    return count_before < limit


def quota_exceeded_error(reset_at: datetime) -> ApiError:
    """上限に達したときのエラー（429、daily_quota_exceeded、retryable=false）。

    リセット日時はタイムゾーン付きの日時で持つ。応答では ISO 8601 で返す。
    """
    if reset_at.tzinfo is None or reset_at.utcoffset() is None:
        raise ValueError("リセット日時にはタイムゾーンが必要です")
    error = build_error(
        ErrorCode.DAILY_QUOTA_EXCEEDED,
        f"1 日あたりの作成数の上限に達しました。{reset_at.isoformat()} にリセットされます。",
    )
    return ApiError(error, quota_reset_at=reset_at)
