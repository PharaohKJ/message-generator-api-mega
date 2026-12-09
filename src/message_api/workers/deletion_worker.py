"""削除ワーカー（要件 21.3〜21.6、21.8、21.10）。

EventBridge Scheduler から定期的に起動され、次の 2 種類の項目を物理削除する。

1. 保持期間を過ぎた Generation_Job と Candidate。API_Client ごとの保持期間
   （``PROFILE`` 項目の ``retention_days``。設定がなければ 365 日）を、作成日時（SK に入っている）
   に足した時刻を ``now`` が過ぎたものが対象になる。判定は現在の設定で行うので、
   保持期間を短くすれば、次の起動で新しい期間に従って削除される（要件 21.5）。
2. ``deleted_at`` が立った項目。Owner 単位の削除（要件 21.6）の受付時に論理削除の印を
   立てた Job と Candidate が対象になる。印は受付の時点までに作成された項目にだけ付くので、
   受付後に作られた項目は消さない（印を見て消すだけなので、この点は自然に守られる）。
   Content_Policy 違反で除いた Candidate にも同じ印が付いており、これも同時に消える。

DynamoDB の TTL は掃き取りが漏れたときの最終手段で、ここでは扱わない（要件 21.5）。

Lambda の実行時間内に終わらないときは、残り時間が少なくなった時点で処理を打ち切り、
``complete=False`` を返す。物理削除は冪等なので、次の起動が続きから同じ処理をやり直せる
（要件 21.10 の「削除が完了するまで削除の処理を続ける」）。期限（保持期間の終了または
印の時刻から 24 時間）を過ぎても残っている項目は、エラーログと件数に出す。
運用者への通知は初版では作らない（design の方針）。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr

from message_api.domain.api_client import DEFAULT_RETENTION_DAYS
from message_api.infra import keys

logger = logging.getLogger(__name__)

ENV_TABLE_NAME = "TABLE_NAME"

# API_Client の設定項目（infra/api_client_store.py と同じ値。ここでは読むだけ）
_PROFILE_SK = "PROFILE"
_CLIENT_PK_PREFIX = "CLIENT#"
_OWNER_MARKER = "#OWNER#"

# 削除の期限（要件 21.5、21.6）。これを過ぎても残っている項目は遅延として報告する
DELETION_DEADLINE = timedelta(hours=24)
# Lambda の残り時間がこれを下回ったら打ち切る
DEFAULT_STOP_MARGIN_MS = 30_000

_SK_PREFIXES = (keys.JOB_SK_PREFIX, keys.CANDIDATE_SK_PREFIX)
_CREATED_AT_LENGTH = 27  # keys.format_created_at の固定幅


@dataclass(frozen=True)
class SweepResult:
    """1 回の掃き取りの結果。"""

    scanned: int = 0
    deleted_expired: int = 0
    deleted_owner: int = 0
    overdue: int = 0
    complete: bool = True

    @property
    def deleted(self) -> int:
        return self.deleted_expired + self.deleted_owner


def load_retention_days(table: Any) -> dict[str, int]:
    """API_Client ごとの現在の保持期間（日数）を読む。"""
    result: dict[str, int] = {}
    kwargs: dict[str, Any] = {
        "FilterExpression": Attr("SK").eq(_PROFILE_SK),
        "ProjectionExpression": "client_id, retention_days",
    }
    while True:
        response = table.scan(**kwargs)
        for item in response.get("Items", []):
            if "client_id" in item and "retention_days" in item:
                result[str(item["client_id"])] = int(item["retention_days"])
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return result
        kwargs["ExclusiveStartKey"] = last_key


def _client_id_of(item: dict[str, Any]) -> str | None:
    """項目の API_Client。属性になければ PK（``CLIENT#<id>#OWNER#<owner>``）から取る。"""
    client_id = item.get("client_id")
    if client_id:
        return str(client_id)
    pk = str(item.get("PK", ""))
    if pk.startswith(_CLIENT_PK_PREFIX) and _OWNER_MARKER in pk:
        return pk[len(_CLIENT_PK_PREFIX) : pk.index(_OWNER_MARKER)]
    return None


def _created_at_of(sk: str) -> datetime | None:
    """SK（``JOB#<日時>#<ID>`` または ``CAND#<日時>#<ID>``）から作成日時を取る。"""
    for prefix in _SK_PREFIXES:
        if sk.startswith(prefix):
            text = sk[len(prefix) : len(prefix) + _CREATED_AT_LENGTH]
            try:
                return datetime.fromisoformat(text)
            except ValueError:
                return None
    return None


def _parse_marked_at(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _scan_data_items(table: Any) -> Iterator[list[dict[str, Any]]]:
    """Job と Candidate の項目（キーと判定に要る属性だけ）を、ページごとに返す。"""
    kwargs: dict[str, Any] = {
        "FilterExpression": Attr("SK").begins_with(keys.JOB_SK_PREFIX)
        | Attr("SK").begins_with(keys.CANDIDATE_SK_PREFIX),
        "ProjectionExpression": "PK, SK, client_id, deleted_at",
    }
    while True:
        response = table.scan(**kwargs)
        yield list(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return
        kwargs["ExclusiveStartKey"] = last_key


def _delete_keys(table: Any, targets: list[dict[str, Any]]) -> None:
    with table.batch_writer() as batch:
        for item in targets:
            batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})


def sweep(
    table: Any,
    now: datetime,
    *,
    retention_days: dict[str, int] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> SweepResult:
    """保持期間切れと論理削除済みの Job・Candidate を物理削除する。

    ``retention_days`` を省略すると ``table`` から読む。``should_stop`` が True を返したら、
    次のページを読む前に打ち切り、``complete=False`` を返す（次の起動が続きを行う）。
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now にはタイムゾーンが必要です")
    retention = load_retention_days(table) if retention_days is None else retention_days

    scanned = deleted_expired = deleted_owner = overdue = 0
    for page in _scan_data_items(table):
        expired: list[dict[str, Any]] = []
        owner_deleted: list[dict[str, Any]] = []
        for item in page:
            scanned += 1
            if "deleted_at" in item:
                marked_at = _parse_marked_at(item["deleted_at"])
                owner_deleted.append(item)
                if marked_at is not None and now - marked_at > DELETION_DEADLINE:
                    overdue += 1
                continue
            created = _created_at_of(str(item["SK"]))
            client_id = _client_id_of(item)
            if created is None or client_id is None:
                continue  # 形が読めない項目は消さない
            days = retention.get(client_id, DEFAULT_RETENTION_DAYS)
            expires_at = created + timedelta(days=days)
            if expires_at <= now:
                expired.append(item)
                if now - expires_at > DELETION_DEADLINE:
                    overdue += 1
        if expired:
            _delete_keys(table, expired)
            deleted_expired += len(expired)
        if owner_deleted:
            _delete_keys(table, owner_deleted)
            deleted_owner += len(owner_deleted)
        if should_stop is not None and should_stop():
            return SweepResult(scanned, deleted_expired, deleted_owner, overdue, complete=False)
    return SweepResult(scanned, deleted_expired, deleted_owner, overdue, complete=True)


def lambda_handler(event: Any, context: Any) -> dict[str, Any]:
    """EventBridge Scheduler から定期的に呼ばれる。"""
    table = boto3.resource("dynamodb").Table(os.environ[ENV_TABLE_NAME])

    def should_stop() -> bool:
        remaining = getattr(context, "get_remaining_time_in_millis", None)
        return remaining is not None and remaining() < DEFAULT_STOP_MARGIN_MS

    result = sweep(table, datetime.now(UTC), should_stop=should_stop)
    if not result.complete:
        logger.warning("削除が時間内に終わらなかった。次の起動で続ける: %s", result)
    if result.overdue:
        # 期限（24 時間）を過ぎて残っていた項目。運用者の通知は初版では作らない
        logger.error("期限を過ぎて削除した項目がある: overdue=%d", result.overdue)
    logger.info("削除ワーカーの結果: %s", result)
    return {
        "scanned": result.scanned,
        "deleted_expired": result.deleted_expired,
        "deleted_owner": result.deleted_owner,
        "overdue": result.overdue,
        "complete": result.complete,
    }
