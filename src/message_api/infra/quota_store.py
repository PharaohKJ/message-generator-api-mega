"""1 日あたりの作成数の日次カウンタの DynamoDB 実装（要件 22.2、22.4、22.5）。

カウンタは ``PK = CLIENT#<client_id>``、``SK = QUOTA#<jst_date>`` の 1 項目で、
API_Client ごと・日本時間の暦日ごとに独立する。増やすときは条件付きの UpdateItem 1 回で行い、
同時に多数のリクエストが来ても上限を超えて予約できない。

呼び出し順序（呼び出し側が守ること）:
    1. 認証・入力の検証・Idempotency の判定を先に行う。既存の Job を返す再送、検証失敗、
       認証失敗では数えない。
    2. 新しい Generation_Job を作ると決まったら、作成の直前に ``try_reserve`` を呼ぶ。
       ``None`` が返ったら ``quota_exceeded_error`` の 429 を返し、Job は作らない。
    3. 予約したが Generation_Job を作らずに終わるとき（作成前の失敗）だけ ``release`` で戻す。
       Generation_Job を作成した後は succeeded でも failed でも戻さない（要件 22.5）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from message_api.domain.quota import jst_date, quota_reset_at

QUOTA_SK_PREFIX = "QUOTA#"

# TTL は翌々日の終わり以降にする。判定は日付つきのキーで行うので、TTL は掃除のためだけ。
_TTL_DAYS_AFTER_DAY_END = 2


def quota_partition_key(client_id: str) -> str:
    """日次カウンタのパーティションキー。"""
    return f"CLIENT#{client_id}"


def quota_sort_key(date: str) -> str:
    """日次カウンタのソートキー（``date`` は ``YYYY-MM-DD``）。"""
    return f"{QUOTA_SK_PREFIX}{date}"


@dataclass(frozen=True)
class QuotaReservation:
    """予約の情報。``date`` は日本時間の暦日、``count`` は予約後の数。"""

    client_id: str
    date: str
    count: int


def _is_conditional_failure(error: ClientError) -> bool:
    return str(error.response.get("Error", {}).get("Code")) == "ConditionalCheckFailedException"


def _ttl_for(now: datetime) -> int:
    """その日の終わりから余裕を持たせた Unix 秒。"""
    return int((quota_reset_at(now) + timedelta(days=_TTL_DAYS_AFTER_DAY_END)).timestamp())


class DynamoQuotaStore:
    """日次カウンタ。使い方はモジュールの docstring を参照。"""

    def __init__(self, table: Any) -> None:
        self._table = table

    def _key(self, client_id: str, date: str) -> dict[str, str]:
        return {"PK": quota_partition_key(client_id), "SK": quota_sort_key(date)}

    def try_reserve(self, client_id: str, limit: int, *, now: datetime) -> QuotaReservation | None:
        """作成数を原子的に 1 増やす。上限に達していれば増やさず None を返す。

        新しい Generation_Job を作ることが決まった後、作成の直前に呼ぶ。
        条件は ``attribute_not_exists(count) OR count < :limit``。
        """
        date = jst_date(now)
        try:
            response = self._table.update_item(
                Key=self._key(client_id, date),
                UpdateExpression="ADD #count :one SET #ttl = :ttl",
                ConditionExpression="attribute_not_exists(#count) OR #count < :limit",
                ExpressionAttributeNames={"#count": "count", "#ttl": "ttl"},
                ExpressionAttributeValues={
                    ":one": 1,
                    ":limit": limit,
                    ":ttl": _ttl_for(now),
                },
                ReturnValues="UPDATED_NEW",
            )
        except ClientError as error:
            if _is_conditional_failure(error):
                return None
            raise
        count = int(response["Attributes"]["count"])
        return QuotaReservation(client_id=client_id, date=date, count=count)

    def release(self, client_id: str, *, now_or_date: datetime | str) -> None:
        """予約を 1 つ戻す。数が 0 のときは何もしない。

        Generation_Job を作成する前に失敗した場合だけ使う。作成した Generation_Job は
        succeeded か failed かを問わず数に含めるので、作成後は呼ばない（要件 22.5）。
        ``now_or_date`` には予約時の ``QuotaReservation.date`` を渡すと、
        日付をまたいでも予約した日のカウンタを戻せる。
        """
        date = now_or_date if isinstance(now_or_date, str) else jst_date(now_or_date)
        try:
            self._table.update_item(
                Key=self._key(client_id, date),
                UpdateExpression="ADD #count :minus_one",
                ConditionExpression="#count > :zero",
                ExpressionAttributeNames={"#count": "count"},
                ExpressionAttributeValues={":minus_one": -1, ":zero": 0},
            )
        except ClientError as error:
            if _is_conditional_failure(error):
                return
            raise

    def current_count(self, client_id: str, *, now: datetime) -> int:
        """その日（日本時間）の現在の数を返す。テストと運用確認用。"""
        response = self._table.get_item(
            Key=self._key(client_id, jst_date(now)), ConsistentRead=True
        )
        item = response.get("Item")
        if item is None:
            return 0
        count = item.get("count", Decimal(0))
        return int(count)
