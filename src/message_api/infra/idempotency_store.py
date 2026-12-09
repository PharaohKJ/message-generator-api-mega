"""冪等性の記録の DynamoDB 実装（要件 15、design の「Idempotency 記録」）。

記録は ``PK = CLIENT#<client_id>#IDEM#<key>``、``SK = IDEM`` の 1 項目で、
API_Client ごとに独立する。登録は条件付き書き込みで原子的に行い、同時に到着した
同じリクエストでも Generation_Job が 1 件だけ作られるようにする。

保持期間の判定は ``received_at`` と ``now`` の比較で行う。DynamoDB の TTL による削除は
数日遅れうるため、期限切れの項目は存在しないものとして扱い、上書きで再登録する。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from botocore.exceptions import ClientError

from message_api.domain.idempotency import (
    RETENTION,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_QUEUED,
    IdemDecision,
    IdemOutcome,
    IdemRecord,
    decide,
    is_expired,
    validate_idempotency_key,
)
from message_api.infra.keys import format_created_at

IDEM_SK = "IDEM"

# DynamoDB の TTL 属性に入れる値は、保持期間の終わりからこの分だけ余裕を持たせる。
# 判定は TTL に頼らないので、掃き取りが漏れたときの最終手段にすぎない。
TTL_MARGIN = timedelta(days=2)

# 競合による再読込の上限
_MAX_ATTEMPTS = 5


def idem_partition_key(client_id: str, key: str) -> str:
    """冪等性の記録のパーティションキー。"""
    return f"CLIENT#{client_id}#IDEM#{key}"


def _never_deleted(_job_id: str) -> bool:
    return False


def _is_conditional_failure(error: ClientError) -> bool:
    return str(error.response.get("Error", {}).get("Code")) == "ConditionalCheckFailedException"


def _parse_time(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def _to_record(item: dict[str, Any]) -> IdemRecord:
    http_status = item.get("http_status")
    return IdemRecord(
        operation=str(item["operation"]),
        request_hash=str(item["request_hash"]),
        received_at=_parse_time(str(item["received_at"])),
        status=str(item["status"]),
        job_id=item.get("job_id"),
        http_status=int(http_status) if isinstance(http_status, Decimal) else None,
        error_code=item.get("error_code"),
        retryable=item.get("retryable"),
    )


class DynamoIdempotencyStore:
    """DynamoDB の Table リソースに対する冪等性ストア。"""

    def __init__(self, table: Any) -> None:
        self._table = table

    def _key(self, client_id: str, key: str) -> dict[str, str]:
        return {"PK": idem_partition_key(client_id, key), "SK": IDEM_SK}

    def begin(
        self,
        client_id: str,
        key: str,
        operation: str,
        request_hash: str,
        *,
        now: datetime,
        is_job_deleted: Callable[[str], bool] = _never_deleted,
    ) -> IdemDecision:
        """初めての依頼を原子的に登録するか、既存の記録から再送を判定する。

        登録できたとき、または新しい試行のときは PROCEED を返す。この場合、呼び出し側は
        新しい Job_ID を発行し、Job を作ったら ``attach_job`` で記録に紐付ける。
        """
        validate_idempotency_key(key)
        for _ in range(_MAX_ATTEMPTS):
            if self._try_register(client_id, key, operation, request_hash, now):
                return IdemDecision(IdemOutcome.PROCEED)
            record = self._get(client_id, key)
            if record is None or is_expired(record.received_at, now):
                # 項目が消えた、または期限切れ。登録をやり直す
                continue
            decision = decide(record, operation, request_hash, now, is_job_deleted)
            if decision.outcome is not IdemOutcome.PROCEED:
                return decision
            # retryable=true の failed。1 つのリクエストだけが新しい試行を引き受ける
            if self._claim_retry(client_id, key, record.job_id):
                return IdemDecision(IdemOutcome.PROCEED)
        # 競合が続いたときは、別のリクエストが処理中とみなす
        return IdemDecision(IdemOutcome.IN_PROGRESS, status=STATUS_QUEUED)

    def attach_job(self, client_id: str, key: str, job_id: str, *, now: datetime) -> None:
        """Generation_Job を作った時点で、記録に job_id と queued を紐付ける。

        保持期間の起点（received_at）は変えない。新しい試行では以前の job_id を上書きする。
        """
        self._table.update_item(
            Key=self._key(client_id, key),
            UpdateExpression=(
                "SET job_id = :j, #s = :q, updated_at = :u "
                "REMOVE http_status, error_code, retryable"
            ),
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":j": job_id,
                ":q": STATUS_QUEUED,
                ":u": format_created_at(now),
            },
        )

    def record_result(
        self,
        client_id: str,
        key: str,
        job_id: str,
        status: str,
        *,
        http_status: int | None = None,
        error_code: str | None = None,
        retryable: bool | None = None,
    ) -> None:
        """処理の終了時に、最終の状態（と failed のエラー情報）を記録する。"""
        names = {"#s": "status"}
        values: dict[str, Any] = {":j": job_id, ":s": status}
        sets = ["#s = :s"]
        removes = []
        for name, value in (
            ("http_status", http_status),
            ("error_code", error_code),
            ("retryable", retryable),
        ):
            if value is None:
                removes.append(name)
            else:
                sets.append(f"{name} = :{name}")
                values[f":{name}"] = value
        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        self._table.update_item(
            Key=self._key(client_id, key),
            UpdateExpression=expression,
            # 別の試行に付け替え済みの記録を、古い試行の結果で上書きしない
            ConditionExpression="attribute_exists(PK) AND job_id = :j",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def release(self, client_id: str, key: str) -> None:
        """Job を作らずにエラー応答を返したとき、そのキーを保持しない（要件 15.9）。"""
        self._table.delete_item(Key=self._key(client_id, key))

    def _try_register(
        self, client_id: str, key: str, operation: str, request_hash: str, now: datetime
    ) -> bool:
        """記録がない、または保持期間切れのときだけ登録する。成功したら True。"""
        cutoff = format_created_at(now - RETENTION)
        item = {
            **self._key(client_id, key),
            "operation": operation,
            "request_hash": request_hash,
            "received_at": format_created_at(now),
            "status": STATUS_PENDING,
            "ttl": int((now + RETENTION + TTL_MARGIN).timestamp()),
        }
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(PK) OR received_at <= :cutoff",
                ExpressionAttributeValues={":cutoff": cutoff},
            )
        except ClientError as error:
            if _is_conditional_failure(error):
                return False
            raise
        return True

    def _claim_retry(self, client_id: str, key: str, old_job_id: str | None) -> bool:
        """retryable=true の failed の記録を pending に戻し、新しい試行を引き受ける。"""
        if old_job_id is None:
            return False
        try:
            self._table.update_item(
                Key=self._key(client_id, key),
                UpdateExpression=("SET #s = :p REMOVE job_id, http_status, error_code, retryable"),
                ConditionExpression="#s = :f AND retryable = :t AND job_id = :j",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":p": STATUS_PENDING,
                    ":f": STATUS_FAILED,
                    ":t": True,
                    ":j": old_job_id,
                },
            )
        except ClientError as error:
            if _is_conditional_failure(error):
                return False
            raise
        return True

    def _get(self, client_id: str, key: str) -> IdemRecord | None:
        response = self._table.get_item(Key=self._key(client_id, key), ConsistentRead=True)
        item = response.get("Item")
        return _to_record(item) if item else None
