"""削除ワーカー（要件 21.3〜21.6、21.8、21.10）。

EventBridge Scheduler から定期的に起動され、次の項目を物理削除する。

1. 保持期間を過ぎた Generation_Job と Candidate。API_Client ごとの保持期間
   （``PROFILE`` 項目の ``retention_days``。設定がなければ 365 日）を、作成日時（SK に入っている）
   に足した時刻を ``now`` が過ぎたものが対象になる。判定は現在の設定で行うので、
   保持期間を短くすれば、次の起動で新しい期間に従って削除される（要件 21.5）。
   Content_Policy 違反で除いた Candidate（``deleted_at`` が立つ）も同時に消える。
2. 論理削除（``deleted_at``）された Project と Event の配下。
   - Project の根（``PROJECT#<pid>``）に印がある: ``PD#<pid>#`` の配下のすべて（Event、Info、
     Document、Generation_Job、Candidate）と、Project と Event の Tag の索引を削除し、最後に根を
     削除する。Owner 単位の削除（要件 21.6）の受付も、Project の根に印を付ける。
   - Event の根（``PD#<pid>#EV#<eid>``）に印がある（Project は削除されていない）: Event の Info と
     Document（``PD#<pid>#EVD#<eid>#``）と、Event の Tag の索引を削除し、最後に根を削除する。
     この Event を指定して作った Generation_Job と Candidate は、Project の生成履歴として残す。
   根を最後に消すので、途中で止まっても、次の起動で同じ根が見つかり、続きを行える。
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
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key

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

# Job と Candidate の SK（``PD#<pid>#JOB#<作成日時>#<ID>``、``PD#<pid>#CAND#...``）。Info の key は
# ``#`` を含められるので、``contains`` で絞ったあと、SK の形を厳密に確かめる。
_DATA_SK = re.compile(r"^PD#[^#]+#(?:JOB|CAND)#(?P<created>[0-9TZ:.\-]{27})#")
_PROJECT_ROOT_SK = re.compile(r"^PROJECT#(?P<pid>[^#]+)$")
_EVENT_ROOT_SK = re.compile(r"^PD#(?P<pid>[^#]+)#EV#(?P<eid>[^#]+)$")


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
    """SK（``PD#<pid>#JOB#<日時>#<ID>``、``PD#<pid>#CAND#<日時>#<ID>``）から作成日時を取る。"""
    match = _DATA_SK.match(sk)
    if match is None:
        return None
    try:
        return datetime.fromisoformat(match.group("created"))
    except ValueError:
        return None


def _parse_marked_at(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _scan(table: Any, filter_expression: Any, projection: str) -> Iterator[list[dict[str, Any]]]:
    """条件に合う項目を、ページごとに返す。"""
    kwargs: dict[str, Any] = {
        "FilterExpression": filter_expression,
        "ProjectionExpression": projection,
    }
    while True:
        response = table.scan(**kwargs)
        yield list(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return
        kwargs["ExclusiveStartKey"] = last_key


def _scan_data_items(table: Any) -> Iterator[list[dict[str, Any]]]:
    """Job と Candidate の項目（キーと判定に要る属性だけ）を、ページごとに返す。"""
    yield from _scan(
        table,
        Attr("SK").contains(keys.JOB_SK_MARKER) | Attr("SK").contains(keys.CANDIDATE_SK_MARKER),
        "PK, SK, client_id, deleted_at",
    )


def _scan_deleted_roots(table: Any) -> Iterator[list[dict[str, Any]]]:
    """論理削除された Project と Event の根を、ページごとに返す。"""
    yield from _scan(
        table,
        Attr("deleted_at").exists()
        & (Attr("SK").begins_with(keys.PROJECT_SK_PREFIX) | Attr("SK").contains("#EV#")),
        "PK, SK, deleted_at, tags",
    )


def _delete_keys(table: Any, targets: list[dict[str, Any]]) -> None:
    with table.batch_writer() as batch:
        for item in targets:
            batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})


def _delete_root(table: Any, root: dict[str, Any]) -> int:
    """根を消す（最後に消す）。実際に存在して消せたときだけ 1 を返す。"""
    response = table.delete_item(Key={"PK": root["PK"], "SK": root["SK"]}, ReturnValues="ALL_OLD")
    return 1 if response.get("Attributes") else 0


def _query_keys(table: Any, pk: str, sk_prefix: str) -> list[dict[str, Any]]:
    """PK の中で SK が接頭辞で始まる項目を、キーと ``tags`` だけ、最後のページまで集める。

    強い整合性で読む。結果整合だと、削除の直前に作られた Info、Document、Event などを
    取りこぼし、そのあと根を消すので、残った項目を後から見つけられなくなる。
    """
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix),
        "ProjectionExpression": "PK, SK, tags",
        "ConsistentRead": True,
    }
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


def _tags_of(item: dict[str, Any]) -> list[str]:
    return [str(tag) for tag in item.get("tags") or ()]


def _purge_project(table: Any, root: dict[str, Any], project_id: str) -> int:
    """削除済みの Project の配下を消し、最後に根を消す。消した項目の数（根を含む）を返す。"""
    pk = str(root["PK"])
    members = _query_keys(table, pk, keys.project_scope_prefix(project_id))
    targets: list[dict[str, Any]] = list(members)
    for member in members:
        match = _EVENT_ROOT_SK.match(str(member["SK"]))
        if match is not None:
            targets.extend(
                {"PK": pk, "SK": keys.tag_event_sk(tag, project_id, match.group("eid"))}
                for tag in _tags_of(member)
            )
    targets.extend({"PK": pk, "SK": keys.tag_project_sk(tag, project_id)} for tag in _tags_of(root))
    # 配下の件数は、実際に存在した項目（Query で読めたもの）だけを数える
    existing = len(members)
    _delete_keys(table, targets)
    return existing + _delete_root(table, root)


def _purge_event(table: Any, root: dict[str, Any], project_id: str, event_id: str) -> int:
    """削除済みの Event の Info・Document と Tag の索引を消し、最後に根を消す。

    この Event を指定して作った Generation_Job と Candidate は、生成履歴として残す。
    """
    pk = str(root["PK"])
    members = _query_keys(table, pk, keys.event_children_prefix(project_id, event_id))
    targets: list[dict[str, Any]] = list(members)
    targets.extend(
        {"PK": pk, "SK": keys.tag_event_sk(tag, project_id, event_id)} for tag in _tags_of(root)
    )
    _delete_keys(table, targets)
    return len(members) + _delete_root(table, root)


def sweep(
    table: Any,
    now: datetime,
    *,
    retention_days: dict[str, int] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> SweepResult:
    """保持期間切れの Job・Candidate と、論理削除済みの Project・Event の配下を物理削除する。

    ``retention_days`` を省略すると ``table`` から読む。``should_stop`` が True を返したら、
    次のページを読む前に打ち切り、``complete=False`` を返す（次の起動が続きを行う）。
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now にはタイムゾーンが必要です")
    retention = load_retention_days(table) if retention_days is None else retention_days
    scanned = deleted_expired = deleted_owner = overdue = 0
    for page in _scan_data_items(table):
        expired: list[dict[str, Any]] = []
        marked: list[dict[str, Any]] = []
        for item in page:
            if _DATA_SK.match(str(item["SK"])) is None:
                continue  # Job と Candidate の SK ではない（Info の key に目印を含むものなど）
            scanned += 1
            if "deleted_at" in item:
                marked_at = _parse_marked_at(item["deleted_at"])
                marked.append(item)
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
        if marked:
            _delete_keys(table, marked)
            deleted_owner += len(marked)
        if should_stop is not None and should_stop():
            return SweepResult(scanned, deleted_expired, deleted_owner, overdue, complete=False)
    for page in _scan_deleted_roots(table):
        for root in page:
            sk = str(root["SK"])
            project_match = _PROJECT_ROOT_SK.match(sk)
            event_match = _EVENT_ROOT_SK.match(sk)
            if project_match is None and event_match is None:
                continue  # 根の SK の形ではない
            scanned += 1
            marked_at = _parse_marked_at(root["deleted_at"])
            if marked_at is not None and now - marked_at > DELETION_DEADLINE:
                overdue += 1
            if project_match is not None:
                deleted_owner += _purge_project(table, root, project_match.group("pid"))
            elif event_match is not None:
                deleted_owner += _purge_event(
                    table, root, event_match.group("pid"), event_match.group("eid")
                )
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
