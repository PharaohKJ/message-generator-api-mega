"""単一テーブルに Project・Event・Info・Document・Tag を保存・取得する ProjectRepository の実装。

キー設計は ``infra/keys.py``、処理の方針は design「操作ごとの DynamoDB の処理」と
「Tag の検索」に従う。要点:
- データは Owner の PK（``CLIENT#<c>#OWNER#<o>``）の中に置く。別の組には、キーの組み立てで届かない。
- Project と Event の根は ``version`` による楽観ロック（3 回までやり直し）。根と Tag の索引は
  1 つのトランザクションで更新し、索引と根の ``tags`` を一致させる。
- 削除は根に ``deleted_at`` を立てる論理削除。配下は、根が削除済みなら到達しない。
- 読み取り（GetItem、Query、BatchGetItem）は、すべて強い整合性（``ConsistentRead=True``）で
  行う。登録・更新・削除の直後の読み出しにも、その結果が反映される。GSI は強い整合性で
  読めないので、GSI1 による Candidate の取得（``mark_candidates_hidden``）だけは結果整合。
- Tag の検索は、最初の Tag の索引を Query し、残りを ``contains`` で AND にして、根を
  BatchGetItem で読み、削除済みを除く。
- 同時の書き込みとの競合（TransactionConflict）で取り消されたトランザクションは、短く待って
  やり直し、続けば ConcurrentUpdateError（409）。boto3 の再試行を使い切ったスロットリングなどの
  一時的な障害は StorageUnavailableError（503）にする（design「操作ごとの失敗の扱い」）。
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import BotoCoreError, ClientError

from message_api.app.ports import (
    ConcurrentUpdateError,
    IncompleteDeletionError,
    InvalidEventPeriodError,
    LimitExceededError,
    Page,
    StorageUnavailableError,
)
from message_api.domain.models import (
    DOCUMENT_COUNT_MAX,
    INFO_COUNT_MAX,
    ContextSources,
    Document,
    Event,
    InfoItem,
    Project,
    Scope,
    Target,
)
from message_api.infra import keys
from message_api.infra.cursor_codec import conditions_hash, decode_cursor, encode_cursor

# 楽観ロックのやり直しを含む、更新の試行回数
_UPDATE_ATTEMPTS = 3
# 一覧と検索で、1 回のページを作るために続けて読む Query の回数の上限
_MAX_QUERIES = 5
# 1 回の Query が読む項目数の最小値（フィルタで減ることがあるので多めに読む）
_MIN_READ_SIZE = 50
# BatchGetItem の 1 回あたりの最大キー数
_BATCH_GET_MAX = 100
# BatchGetItem が UnprocessedKeys を返したときの、最初の 1 回を含む試行回数と、読み直す前の
# 待ち（秒。読み直すたびに倍にする）。使い切ったら StorageUnavailableError（503）にする
_BATCH_GET_ATTEMPTS = 5
_BATCH_GET_BACKOFF_SECONDS = 0.05
# TransactWriteItems の 1 回あたりの最大項目数
_TRANSACT_MAX = 100
# 同時の書き込みとの競合（TransactionConflict）でやり直す前の待ち（秒）。やり直すたびに倍にする
_CONFLICT_BACKOFF_SECONDS = 0.05
# boto3 の再試行を使い切った後も一時的な障害として扱うエラーコード（design「操作ごとの失敗の扱い」）
_UNAVAILABLE_CODES = frozenset(
    {
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "RequestLimitExceeded",
        "InternalServerError",
        "ServiceUnavailable",
    }
)
# トランザクションの取り消しの理由のうち、スロットリングを示すもの
_THROTTLED_REASONS = frozenset({"ProvisionedThroughputExceeded", "ThrottlingError"})

_EVENT_UPDATABLE = frozenset({"name", "starts_at", "ends_at", "tags"})

_ALIVE = "attribute_exists(PK) AND attribute_not_exists(deleted_at)"


def _iso(value: datetime) -> str:
    return value.isoformat()


def _opt_iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _opt_dt(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


def _alive(item: dict[str, Any] | None) -> bool:
    return item is not None and "deleted_at" not in item


def _project_from_item(item: dict[str, Any]) -> Project:
    return Project(
        project_id=item["project_id"],
        name=item["name"],
        tags=tuple(item["tags"]),
        version=int(item["version"]),
        created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]),
    )


def _event_from_item(item: dict[str, Any]) -> Event:
    return Event(
        event_id=item["event_id"],
        project_id=item["project_id"],
        name=item["name"],
        starts_at=_opt_dt(item.get("starts_at")),
        ends_at=_opt_dt(item.get("ends_at")),
        tags=tuple(item["tags"]),
        version=int(item["version"]),
        created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]),
    )


def _info_from_item(item: dict[str, Any]) -> InfoItem:
    return InfoItem(
        key=item["key"],
        value=item["value"],
        created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]),
    )


def _document_from_item(item: dict[str, Any]) -> Document:
    return Document(
        document_id=item["document_id"],
        title=item["title"],
        body=item["body"],
        created_at=datetime.fromisoformat(item["created_at"]),
        updated_at=datetime.fromisoformat(item["updated_at"]),
    )


def _cancel_codes(error: ClientError) -> list[str] | None:
    """TransactionCanceledException なら、項目ごとの失敗の理由の一覧を返す。それ以外は None。"""
    response = error.response
    if response.get("Error", {}).get("Code") != "TransactionCanceledException":
        return None
    reasons = response.get("CancellationReasons") or []
    return [str(reason.get("Code", "None")) for reason in reasons]


def _translate_storage_errors[**P, R](method: Callable[P, R]) -> Callable[P, R]:
    """公開メソッドから出る DynamoDB の一時的な障害と競合を、port の例外にする。

    スロットリングなど（``_UNAVAILABLE_CODES``）は StorageUnavailableError、トランザクションの外の
    書き込みが進行中のトランザクションと競合した ``TransactionConflictException`` は
    ConcurrentUpdateError。それ以外の例外はそのまま送出する。
    """

    @functools.wraps(method)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return method(*args, **kwargs)
        except ClientError as error:
            code = error.response.get("Error", {}).get("Code")
            if code in _UNAVAILABLE_CODES:
                raise StorageUnavailableError("保存先が一時的に使えません") from error
            if code == "TransactionConflictException":
                raise ConcurrentUpdateError("同時の書き込みと競合しました") from error
            raise

    return wrapper


def _storage_errors[T](cls: type[T]) -> type[T]:
    """クラスの公開メソッド（名前が ``_`` で始まらないもの）を、``_translate_storage_errors`` で
    包む。"""
    for name, member in list(vars(cls).items()):
        if not name.startswith("_") and callable(member):
            setattr(cls, name, _translate_storage_errors(member))
    return cls


@_storage_errors
class DynamoProjectRepository:
    """ProjectRepository の DynamoDB 実装。

    ``cursor_secret`` は一覧と検索のカーソルの署名鍵（SSM の署名用シークレット）。
    ``sleep`` は、競合でやり直す前の待ちに使う（テストで差し替える）。
    """

    def __init__(
        self,
        table: Any,
        *,
        cursor_secret: bytes | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._table = table
        self._client = table.meta.client
        self._table_name: str = table.name
        self._cursor_secret = cursor_secret or b""
        self._sleep = sleep

    # ------------------------------------------------------------------ 共通

    @staticmethod
    def _pk(scope: Scope) -> str:
        return keys.owner_partition_key(scope.client_id, scope.owner_id)

    def _get_root(self, scope: Scope, sk: str) -> dict[str, Any] | None:
        """根の項目を強い整合性で読む。存在しない、または削除済みなら None。"""
        response = self._table.get_item(Key={"PK": self._pk(scope), "SK": sk}, ConsistentRead=True)
        item: dict[str, Any] | None = response.get("Item")
        return item if _alive(item) else None

    def _owner_root(self, scope: Scope, target: Target) -> bool:
        """Info・Document の持ち主（Project、Event があれば Event も）が生きているか。"""
        if self._get_root(scope, keys.project_sk(target.project_id)) is None:
            return False
        if target.event_id is None:
            return True
        return self._get_root(scope, keys.event_sk(target.project_id, target.event_id)) is not None

    def _alive_check(self, scope: Scope, sk: str) -> dict[str, Any]:
        """トランザクションの ConditionCheck（根が存在し、削除されていない）。"""
        return {
            "ConditionCheck": {
                "TableName": self._table_name,
                "Key": {"PK": self._pk(scope), "SK": sk},
                "ConditionExpression": _ALIVE,
            }
        }

    def _owner_checks(self, scope: Scope, target: Target) -> list[dict[str, Any]]:
        checks = [self._alive_check(scope, keys.project_sk(target.project_id))]
        if target.event_id is not None:
            checks.append(
                self._alive_check(scope, keys.event_sk(target.project_id, target.event_id))
            )
        return checks

    def _transact(self, items: list[dict[str, Any]]) -> list[str] | None:
        """TransactWriteItems を実行する。成功なら None、取り消されたら理由の一覧を項目の順で返す。

        条件の失敗（``ConditionalCheckFailed``）を含まず、同時の書き込みとの競合
        （``TransactionConflict``）で取り消されたときは、待ちを倍にしながら合わせて
        ``_UPDATE_ATTEMPTS`` 回まで実行し、続けば ConcurrentUpdateError を送出する。
        スロットリングで取り消されたときは StorageUnavailableError を送出する。
        """
        for attempt in range(_UPDATE_ATTEMPTS):
            try:
                self._client.transact_write_items(TransactItems=items)
            except ClientError as error:
                codes = _cancel_codes(error)
                if codes is None:
                    raise
                if "ConditionalCheckFailed" in codes:
                    return codes
                if _THROTTLED_REASONS.intersection(codes):
                    raise StorageUnavailableError("保存先が一時的に使えません") from error
                if "TransactionConflict" not in codes:
                    return codes
                if attempt + 1 < _UPDATE_ATTEMPTS:
                    self._sleep(_CONFLICT_BACKOFF_SECONDS * 2**attempt)
                continue
            return None
        raise ConcurrentUpdateError("同時の書き込みとの競合が続いたため、書き込めませんでした")

    def _count(self, scope: Scope, prefix: str) -> int:
        """接頭辞に合う項目の数を、強い整合性で数える。"""
        total = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(scope)) & Key("SK").begins_with(prefix),
            "Select": "COUNT",
            "ConsistentRead": True,
        }
        while True:
            response = self._table.query(**kwargs)
            total += int(response["Count"])
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return total
            kwargs["ExclusiveStartKey"] = last_key

    def _query_all(
        self, scope: Scope, prefix: str, *, forward: bool = True
    ) -> list[dict[str, Any]]:
        """接頭辞に合う項目を、強い整合性で最後のページまで集める。

        直前に登録した Info と Document も、一覧と生成の背景資料に入る（要件 8.4）。
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(scope)) & Key("SK").begins_with(prefix),
            "ScanIndexForward": forward,
            "ConsistentRead": True,
        }
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            kwargs["ExclusiveStartKey"] = last_key

    def _batch_get(self, scope: Scope, sks: Sequence[str]) -> dict[str, dict[str, Any]]:
        """根を BatchGetItem で強い整合性で読み、SK をキーにした辞書で返す。

        存在しないものは含めない。直前に削除した Project と Event は、削除済みとして読める
        （要件 6.5）。UnprocessedKeys は ``_BATCH_GET_ATTEMPTS`` 回まで読み直し、それでも残れば
        StorageUnavailableError を送出する（Lambda のタイムアウトまで送り続けない）。
        """
        found: dict[str, dict[str, Any]] = {}
        unique = list(dict.fromkeys(sks))
        for start in range(0, len(unique), _BATCH_GET_MAX):
            request: dict[str, Any] = {
                self._table_name: {
                    "Keys": [
                        {"PK": self._pk(scope), "SK": sk}
                        for sk in unique[start : start + _BATCH_GET_MAX]
                    ],
                    "ConsistentRead": True,
                }
            }
            for attempt in range(_BATCH_GET_ATTEMPTS):
                if attempt:
                    # 読めなかったキー（スロットリングなど）は、待ちを倍にしながら読み直す
                    self._sleep(_BATCH_GET_BACKOFF_SECONDS * 2 ** (attempt - 1))
                response = self._client.batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(self._table_name, []):
                    found[item["SK"]] = item
                request = response.get("UnprocessedKeys") or {}
                if not request:
                    break
            else:
                raise StorageUnavailableError(
                    "保存先が一時的に使えません（読めないキーが残りました）"
                )
        return found

    def _page(
        self,
        scope: Scope,
        *,
        key_condition: Any,
        prefix: str,
        filter_expression: Any | None,
        operation: str,
        condition_parts: Sequence[Any],
        limit: int,
        cursor: str | None,
        resolve: Callable[[list[dict[str, Any]]], list[Any]],
    ) -> Page[Any]:
        """新しい順の Query を、強い整合性でページングする。

        直前の作成、Tag の変更、削除も、一覧と Tag 検索に反映される（要件 6.4、6.5、7.1）。
        ``resolve`` は、Query で得た項目を、返す対象（削除済みを除く）に変える。順序は保つ。
        ``limit + 1`` 件が揃うか、読み切るか、``_MAX_QUERIES`` 回読むまで続ける。
        カーソルは、最後に返した項目（または読み終えた位置）の SK を署名したもの。
        """
        if not 1 <= limit <= 100:
            raise ValueError("limit は 1 以上 100 以下にしてください")
        cond_hash = conditions_hash(operation, *condition_parts)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": key_condition,
            "ScanIndexForward": False,
            "Limit": max(limit + 1, _MIN_READ_SIZE),
            "ConsistentRead": True,
        }
        if filter_expression is not None:
            kwargs["FilterExpression"] = filter_expression
        if cursor is not None:
            start_sk = decode_cursor(
                self._cursor_secret, cursor, scope.client_id, scope.owner_id, cond_hash, prefix
            )
            kwargs["ExclusiveStartKey"] = {"PK": self._pk(scope), "SK": start_sk}

        matched: list[Any] = []
        matched_sks: list[str] = []
        next_sk: str | None = None
        resume_sk: str | None = None
        exhausted = False
        for _ in range(_MAX_QUERIES):
            response = self._table.query(**kwargs)
            for sk, entity in resolve(response.get("Items", [])):
                if len(matched) == limit:
                    next_sk = matched_sks[-1]  # limit 件の次がある
                    break
                matched.append(entity)
                matched_sks.append(sk)
            if next_sk is not None:
                break
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                exhausted = True
                break
            kwargs["ExclusiveStartKey"] = last_key
            resume_sk = last_key["SK"]
        if next_sk is None and not exhausted:
            next_sk = resume_sk  # 読む回数の上限に達した。続きはカーソルで読む
        token = None
        if next_sk is not None:
            token = encode_cursor(
                self._cursor_secret, next_sk, scope.client_id, scope.owner_id, cond_hash
            )
        return Page(items=tuple(matched), next_cursor=token)

    # ------------------------------------------------------------------ Project

    def _tag_puts(
        self,
        scope: Scope,
        tags: Sequence[str],
        sk_for: Callable[[str], str],
        attrs: dict[str, Any],
        all_tags: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Tag の索引を作る Put の一覧。索引は、その対象の全 Tag（``all_tags``）を集合で持つ。"""
        full = set(tags if all_tags is None else all_tags)
        return [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": {
                        "PK": self._pk(scope),
                        "SK": sk_for(tag),
                        "entity": "tag_index",
                        **attrs,
                        "tags": full,
                    },
                }
            }
            for tag in tags
        ]

    def _info_puts(
        self, scope: Scope, project_id: str, event_id: str | None, info: Sequence[InfoItem]
    ) -> list[dict[str, Any]]:
        return [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": {
                        "PK": self._pk(scope),
                        "SK": keys.info_sk(project_id, item.key, event_id),
                        "entity": "info",
                        "key": item.key,
                        "value": item.value,
                        "created_at": _iso(item.created_at),
                        "updated_at": _iso(item.updated_at),
                    },
                }
            }
            for item in info
        ]

    def create_project(self, scope: Scope, project: Project, info: Sequence[InfoItem]) -> None:
        root = {
            "PK": self._pk(scope),
            "SK": keys.project_sk(project.project_id),
            "entity": "project",
            "project_id": project.project_id,
            "name": project.name,
            "tags": list(project.tags),
            "version": project.version,
            "created_at": _iso(project.created_at),
            "updated_at": _iso(project.updated_at),
        }
        items: list[dict[str, Any]] = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": root,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
        ]
        items += self._tag_puts(
            scope,
            project.tags,
            lambda tag: keys.tag_project_sk(tag, project.project_id),
            {"project_id": project.project_id},
        )
        items += self._info_puts(scope, project.project_id, None, info)
        codes = self._transact(items)
        if codes is not None:
            raise RuntimeError(f"Project を作成できませんでした: {codes}")

    def get_project(self, scope: Scope, project_id: str) -> Project | None:
        root = self._get_root(scope, keys.project_sk(project_id))
        return None if root is None else _project_from_item(root)

    def list_projects(
        self, scope: Scope, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Project]:
        pk = Key("PK").eq(self._pk(scope))
        if not tags:
            prefix = keys.PROJECT_SK_PREFIX
            return self._page(
                scope,
                key_condition=pk & Key("SK").begins_with(prefix),
                prefix=prefix,
                filter_expression=Attr("deleted_at").not_exists(),
                operation="projects",
                condition_parts=[],
                limit=limit,
                cursor=cursor,
                resolve=lambda items: [(i["SK"], _project_from_item(i)) for i in items],
            )
        prefix = keys.tag_project_prefix(tags[0])

        def resolve(items: list[dict[str, Any]]) -> list[Any]:
            roots = self._batch_get(scope, [keys.project_sk(i["project_id"]) for i in items])
            result = []
            for item in items:
                root = roots.get(keys.project_sk(item["project_id"]))
                if _alive(root):
                    assert root is not None
                    result.append((item["SK"], _project_from_item(root)))
            return result

        return self._page(
            scope,
            key_condition=pk & Key("SK").begins_with(prefix),
            prefix=prefix,
            filter_expression=_contains_all(tags[1:]),
            operation="projects_by_tag",
            condition_parts=[list(tags)],
            limit=limit,
            cursor=cursor,
            resolve=resolve,
        )

    def _update_root(
        self,
        scope: Scope,
        *,
        root_sk: str,
        parent_sk: str | None,
        attrs: Mapping[str, Any],
        tags: Sequence[str] | None,
        tag_sk: Callable[[str], str],
        index_attrs: dict[str, Any],
        now: datetime,
        check: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any] | None:
        """根を version の楽観ロックで更新する。Tag を変えるときは、索引も同じ transaction で直す。

        根が存在しない、または親が存在しなければ None。version の競合は読み直して 3 回まで
        やり直し、収まらなければ ConcurrentUpdateError。同時の書き込みとの競合
        （TransactionConflict）は ``_transact`` の中でやり直す。
        ``check`` は、やり直しのたびに読み直した根を受け取り、更新できないときは例外を送出する。
        書き込みは、その根の version を条件にするので、判定に使った値のまま更新される。
        """
        pk = self._pk(scope)
        for _ in range(_UPDATE_ATTEMPTS):
            root = self._get_root(scope, root_sk)
            if root is None:
                return None
            if parent_sk is not None and self._get_root(scope, parent_sk) is None:
                return None
            if check is not None:
                check(root)
            version = int(root["version"])
            names: dict[str, str] = {}
            values: dict[str, Any] = {":u": _iso(now), ":nv": version + 1, ":v": version}
            sets = ["updated_at = :u", "version = :nv"]
            for index, (attr, value) in enumerate(attrs.items()):
                names[f"#a{index}"] = attr
                values[f":a{index}"] = value
                sets.append(f"#a{index} = :a{index}")
            if tags is not None:
                names["#t"] = "tags"
                values[":t"] = list(tags)
                sets.append("#t = :t")
            update: dict[str, Any] = {
                "TableName": self._table_name,
                "Key": {"PK": pk, "SK": root_sk},
                "UpdateExpression": "SET " + ", ".join(sets),
                "ConditionExpression": f"{_ALIVE} AND version = :v",
                "ExpressionAttributeValues": values,
            }
            if names:
                update["ExpressionAttributeNames"] = names
            items: list[dict[str, Any]] = [{"Update": update}]
            if parent_sk is not None:
                items.append(self._alive_check(scope, parent_sk))
            if tags is not None:
                items += self._index_changes(
                    scope, set(root["tags"]), tuple(tags), tag_sk, index_attrs
                )
            codes = self._transact(items)
            if codes is None:
                merged = dict(root)
                merged.update(attrs)
                merged.update({"updated_at": _iso(now), "version": version + 1})
                if tags is not None:
                    merged["tags"] = list(tags)
                return merged
            if codes[0] == "ConditionalCheckFailed":
                continue  # 読み直してやり直す（削除済みなら次の読み取りで None になる）
            if parent_sk is not None and len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                return None
            raise RuntimeError(f"更新できませんでした: {codes}")
        raise ConcurrentUpdateError("同時の更新が続いたため、更新できませんでした")

    def _index_changes(
        self,
        scope: Scope,
        old: set[str],
        new: tuple[str, ...],
        tag_sk: Callable[[str], str],
        index_attrs: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Tag の付け替えの索引操作（外した Tag は削除、増えた Tag は作成、残る Tag は更新）。"""
        if old == set(new):
            return []
        pk = self._pk(scope)
        items: list[dict[str, Any]] = [
            {"Delete": {"TableName": self._table_name, "Key": {"PK": pk, "SK": tag_sk(tag)}}}
            for tag in sorted(old - set(new))
        ]
        added = [tag for tag in new if tag not in old]
        items += self._tag_puts(scope, added, tag_sk, index_attrs, all_tags=new)
        items += [
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": {"PK": pk, "SK": tag_sk(tag)},
                    "UpdateExpression": "SET #t = :s",
                    "ExpressionAttributeNames": {"#t": "tags"},
                    "ExpressionAttributeValues": {":s": set(new)},
                }
            }
            for tag in new
            if tag in old
        ]
        return items

    def update_project(
        self,
        scope: Scope,
        project_id: str,
        name: str | None,
        tags: Sequence[str] | None,
        now: datetime,
    ) -> Project | None:
        attrs = {} if name is None else {"name": name}
        root = self._update_root(
            scope,
            root_sk=keys.project_sk(project_id),
            parent_sk=None,
            attrs=attrs,
            tags=tags,
            tag_sk=lambda tag: keys.tag_project_sk(tag, project_id),
            index_attrs={"project_id": project_id},
            now=now,
        )
        return None if root is None else _project_from_item(root)

    def _mark_deleted(self, scope: Scope, sk: str, now: datetime) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": {"PK": self._pk(scope), "SK": sk},
                "UpdateExpression": "SET deleted_at = :d",
                "ConditionExpression": _ALIVE,
                "ExpressionAttributeValues": {":d": _iso(now)},
            }
        }

    def delete_project(self, scope: Scope, project_id: str, now: datetime) -> bool:
        codes = self._transact([self._mark_deleted(scope, keys.project_sk(project_id), now)])
        if codes is None:
            return True
        if codes[0] == "ConditionalCheckFailed":
            return False
        raise RuntimeError(f"Project を削除できませんでした: {codes}")

    # ------------------------------------------------------------------ Event

    def create_event(self, scope: Scope, event: Event, info: Sequence[InfoItem]) -> bool:
        pid = event.project_id
        root = {
            "PK": self._pk(scope),
            "SK": keys.event_sk(pid, event.event_id),
            "entity": "event",
            "event_id": event.event_id,
            "project_id": pid,
            "name": event.name,
            "starts_at": _opt_iso(event.starts_at),
            "ends_at": _opt_iso(event.ends_at),
            "tags": list(event.tags),
            "version": event.version,
            "created_at": _iso(event.created_at),
            "updated_at": _iso(event.updated_at),
        }
        items: list[dict[str, Any]] = [
            self._alive_check(scope, keys.project_sk(pid)),
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": root,
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            },
        ]
        items += self._tag_puts(
            scope,
            event.tags,
            lambda tag: keys.tag_event_sk(tag, pid, event.event_id),
            {"project_id": pid, "event_id": event.event_id},
        )
        items += self._info_puts(scope, pid, event.event_id, info)
        codes = self._transact(items)
        if codes is None:
            return True
        if codes[0] == "ConditionalCheckFailed":
            return False
        raise RuntimeError(f"Event を作成できませんでした: {codes}")

    def get_event(self, scope: Scope, project_id: str, event_id: str) -> Event | None:
        if self._get_root(scope, keys.project_sk(project_id)) is None:
            return None
        root = self._get_root(scope, keys.event_sk(project_id, event_id))
        return None if root is None else _event_from_item(root)

    def list_events(
        self, scope: Scope, project_id: str, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Event] | None:
        if self._get_root(scope, keys.project_sk(project_id)) is None:
            return None
        pk = Key("PK").eq(self._pk(scope))
        if not tags:
            prefix = keys.event_list_prefix(project_id)
            return self._page(
                scope,
                key_condition=pk & Key("SK").begins_with(prefix),
                prefix=prefix,
                filter_expression=Attr("deleted_at").not_exists(),
                operation="events",
                condition_parts=[project_id],
                limit=limit,
                cursor=cursor,
                resolve=lambda items: [(i["SK"], _event_from_item(i)) for i in items],
            )
        return self._search_events(scope, project_id, tags, limit, cursor)

    def search_events(
        self, scope: Scope, tags: Sequence[str], limit: int, cursor: str | None
    ) -> Page[Event]:
        if not tags:
            raise ValueError("Tag を 1 個以上指定してください")
        return self._search_events(scope, None, tags, limit, cursor)

    def _search_events(
        self,
        scope: Scope,
        project_id: str | None,
        tags: Sequence[str],
        limit: int,
        cursor: str | None,
    ) -> Page[Event]:
        """Event を Tag の AND で検索する。Project を指定しなければ Owner 全体。"""
        prefix = keys.tag_event_prefix(tags[0], project_id)

        def resolve(items: list[dict[str, Any]]) -> list[Any]:
            sks = [keys.event_sk(i["project_id"], i["event_id"]) for i in items]
            sks += [keys.project_sk(i["project_id"]) for i in items]
            roots = self._batch_get(scope, sks)
            result = []
            for item in items:
                event_root = roots.get(keys.event_sk(item["project_id"], item["event_id"]))
                project_root = roots.get(keys.project_sk(item["project_id"]))
                if _alive(event_root) and _alive(project_root):
                    assert event_root is not None
                    result.append((item["SK"], _event_from_item(event_root)))
            return result

        return self._page(
            scope,
            key_condition=Key("PK").eq(self._pk(scope)) & Key("SK").begins_with(prefix),
            prefix=prefix,
            filter_expression=_contains_all(tags[1:]),
            operation="events_by_tag",
            condition_parts=[project_id, list(tags)],
            limit=limit,
            cursor=cursor,
            resolve=resolve,
        )

    def update_event(
        self,
        scope: Scope,
        project_id: str,
        event_id: str,
        changes: Mapping[str, Any],
        now: datetime,
    ) -> Event | None:
        unknown = set(changes) - _EVENT_UPDATABLE
        if unknown:
            raise ValueError(f"更新できない項目です: {sorted(unknown)}")
        attrs: dict[str, Any] = {}
        if "name" in changes:
            attrs["name"] = changes["name"]
        for field in ("starts_at", "ends_at"):
            if field in changes:
                attrs[field] = _opt_iso(changes[field])
        tags = tuple(changes["tags"]) if "tags" in changes else None

        def check_period(root: dict[str, Any]) -> None:
            # 渡されなかった側は、この試行で読んだ根の値を使う。書き込みはこの根の version を
            # 条件にするので、同時の PATCH で前後が逆の組が保存されることはない
            starts_at = (
                changes["starts_at"] if "starts_at" in changes else _opt_dt(root.get("starts_at"))
            )
            ends_at = changes["ends_at"] if "ends_at" in changes else _opt_dt(root.get("ends_at"))
            if starts_at is not None and ends_at is not None and ends_at < starts_at:
                raise InvalidEventPeriodError("ends_at が starts_at より前になります")

        root = self._update_root(
            scope,
            root_sk=keys.event_sk(project_id, event_id),
            parent_sk=keys.project_sk(project_id),
            attrs=attrs,
            tags=tags,
            tag_sk=lambda tag: keys.tag_event_sk(tag, project_id, event_id),
            index_attrs={"project_id": project_id, "event_id": event_id},
            now=now,
            check=check_period,
        )
        return None if root is None else _event_from_item(root)

    def delete_event(self, scope: Scope, project_id: str, event_id: str, now: datetime) -> bool:
        codes = self._transact(
            [
                self._mark_deleted(scope, keys.event_sk(project_id, event_id), now),
                self._alive_check(scope, keys.project_sk(project_id)),
            ]
        )
        if codes is None:
            return True
        if "ConditionalCheckFailed" in codes:
            return False
        raise RuntimeError(f"Event を削除できませんでした: {codes}")

    # ------------------------------------------------------------------ Info

    def put_info(
        self, scope: Scope, target: Target, key: str, value: str, now: datetime
    ) -> tuple[InfoItem, bool] | None:
        if not self._owner_root(scope, target):
            return None
        sk = keys.info_sk(target.project_id, key, target.event_id)
        existing = self._table.get_item(Key={"PK": self._pk(scope), "SK": sk}, ConsistentRead=True)
        current: dict[str, Any] | None = existing.get("Item")
        created = current is None
        if created and self._count(scope, keys.info_prefix(target.project_id, target.event_id)) >= (
            INFO_COUNT_MAX
        ):
            raise LimitExceededError(f"Info は {INFO_COUNT_MAX} 件までです")
        update = {
            "Update": {
                "TableName": self._table_name,
                "Key": {"PK": self._pk(scope), "SK": sk},
                "UpdateExpression": (
                    "SET entity = :e, #k = :key, #v = :value, updated_at = :now, "
                    "created_at = if_not_exists(created_at, :now)"
                ),
                "ExpressionAttributeNames": {"#k": "key", "#v": "value"},
                "ExpressionAttributeValues": {
                    ":e": "info",
                    ":key": key,
                    ":value": value,
                    ":now": _iso(now),
                },
            }
        }
        codes = self._transact([*self._owner_checks(scope, target), update])
        if codes is not None:
            if "ConditionalCheckFailed" in codes:
                return None
            raise RuntimeError(f"Info を登録できませんでした: {codes}")
        created_at = now if current is None else datetime.fromisoformat(current["created_at"])
        return InfoItem(key=key, value=value, created_at=created_at, updated_at=now), created

    def get_info(self, scope: Scope, target: Target, key: str) -> InfoItem | None:
        if not self._owner_root(scope, target):
            return None
        sk = keys.info_sk(target.project_id, key, target.event_id)
        item = self._table.get_item(Key={"PK": self._pk(scope), "SK": sk}, ConsistentRead=True)
        found: dict[str, Any] | None = item.get("Item")
        return None if found is None else _info_from_item(found)

    def list_info(self, scope: Scope, target: Target) -> list[InfoItem] | None:
        if not self._owner_root(scope, target):
            return None
        prefix = keys.info_prefix(target.project_id, target.event_id)
        return [_info_from_item(item) for item in self._query_all(scope, prefix)]

    def delete_info(self, scope: Scope, target: Target, key: str) -> bool:
        if not self._owner_root(scope, target):
            return False
        sk = keys.info_sk(target.project_id, key, target.event_id)
        return self._delete_existing(scope, sk)

    def _delete_existing(self, scope: Scope, sk: str) -> bool:
        """項目が存在するときだけ削除する。存在しなければ False。"""
        try:
            self._table.delete_item(
                Key={"PK": self._pk(scope), "SK": sk}, ConditionExpression="attribute_exists(PK)"
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    # ------------------------------------------------------------------ Document

    def create_document(self, scope: Scope, target: Target, document: Document) -> bool:
        if not self._owner_root(scope, target):
            return False
        prefix = keys.document_prefix(target.project_id, target.event_id)
        if self._count(scope, prefix) >= DOCUMENT_COUNT_MAX:
            raise LimitExceededError(f"Document は {DOCUMENT_COUNT_MAX} 件までです")
        put = {
            "Put": {
                "TableName": self._table_name,
                "Item": {
                    "PK": self._pk(scope),
                    "SK": keys.document_sk(
                        target.project_id, document.document_id, target.event_id
                    ),
                    "entity": "document",
                    "document_id": document.document_id,
                    "title": document.title,
                    "body": document.body,
                    "created_at": _iso(document.created_at),
                    "updated_at": _iso(document.updated_at),
                },
                "ConditionExpression": "attribute_not_exists(PK)",
            }
        }
        codes = self._transact([*self._owner_checks(scope, target), put])
        if codes is None:
            return True
        if codes[0] == "ConditionalCheckFailed" or (
            target.event_id is not None and codes[1] == "ConditionalCheckFailed"
        ):
            return False
        raise RuntimeError(f"Document を作成できませんでした: {codes}")

    def get_document(self, scope: Scope, target: Target, document_id: str) -> Document | None:
        if not self._owner_root(scope, target):
            return None
        sk = keys.document_sk(target.project_id, document_id, target.event_id)
        response = self._table.get_item(Key={"PK": self._pk(scope), "SK": sk}, ConsistentRead=True)
        found: dict[str, Any] | None = response.get("Item")
        return None if found is None else _document_from_item(found)

    def list_documents(self, scope: Scope, target: Target) -> list[Document] | None:
        if not self._owner_root(scope, target):
            return None
        prefix = keys.document_prefix(target.project_id, target.event_id)
        documents = [_document_from_item(item) for item in self._query_all(scope, prefix)]
        # SK の Document_ID（ULID）の時刻はミリ秒単位で、その後ろは乱数なので、同じミリ秒に
        # 作った Document は SK の順が作成の順にならない。作成日時と ID で並べ直す
        documents.sort(key=lambda doc: (doc.created_at, doc.document_id))
        return documents

    def update_document(
        self,
        scope: Scope,
        target: Target,
        document_id: str,
        title: str | None,
        body: str | None,
        now: datetime,
    ) -> Document | None:
        if not self._owner_root(scope, target):
            return None
        names: dict[str, str] = {}
        values: dict[str, Any] = {":now": _iso(now)}
        sets = ["updated_at = :now"]
        for field, value in (("title", title), ("body", body)):
            if value is not None:
                names[f"#{field}"] = field
                values[f":{field}"] = value
                sets.append(f"#{field} = :{field}")
        kwargs: dict[str, Any] = {
            "Key": {
                "PK": self._pk(scope),
                "SK": keys.document_sk(target.project_id, document_id, target.event_id),
            },
            "UpdateExpression": "SET " + ", ".join(sets),
            "ConditionExpression": "attribute_exists(PK)",
            "ExpressionAttributeValues": values,
            "ReturnValues": "ALL_NEW",
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names
        try:
            response = self._table.update_item(**kwargs)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise
        return _document_from_item(response["Attributes"])

    def delete_document(self, scope: Scope, target: Target, document_id: str) -> bool:
        if not self._owner_root(scope, target):
            return False
        sk = keys.document_sk(target.project_id, document_id, target.event_id)
        return self._delete_existing(scope, sk)

    # ------------------------------------------------------------------ Owner の削除と履歴の非表示
    def mark_owner_deleted(
        self,
        scope: Scope,
        deleted_at: datetime,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> int:
        """Owner の Project の根に ``deleted_at`` を立てる。

        ``deleted_at``（受付の時点）までに作られた Project だけが対象で、それより後に作られた
        Project には触れない（``created_at`` で判定する）。
        すでに印のある Project は数えず、印も上書きしない。Project の根を 100 件ずつのページで
        読み、ページごとに 1 つのトランザクションで印を付ける（全件を集めてから書くと、Project が
        多いときに読むだけで Lambda の時間を使い切り、印が 1 件も残らない）。印を付けた件数を返す。
        条件に失敗した項目（根がもうない）は除いて、同じトランザクションをやり直す
        （``if_not_exists`` なので、何度書いても結果は同じ）。同時の書き込みとの競合が続いたとき
        と、トランザクションの前に ``should_stop`` が真を返したときは、IncompleteDeletionError を
        送出する。付けた印は残るので、再度の呼び出しで残りに印を付ける。
        """
        stop = should_stop or (lambda: False)
        cutoff = _iso(deleted_at)
        marked = 0
        for page in self._owner_deletion_pages(scope, deleted_at):
            chunk = page
            while chunk:
                if stop():
                    raise IncompleteDeletionError(marked, len(chunk))
                try:
                    codes = self._transact(self._owner_marks(scope, chunk, cutoff))
                except ConcurrentUpdateError:
                    raise IncompleteDeletionError(marked, len(chunk)) from None
                if codes is None:
                    marked += len(chunk)
                    break
                if "ConditionalCheckFailed" not in codes:
                    raise RuntimeError(f"Owner の Project に印を付けられませんでした: {codes}")
                chunk = [
                    sk
                    for sk, code in zip(chunk, codes, strict=True)
                    if code != "ConditionalCheckFailed"
                ]
        return marked

    def _owner_deletion_pages(self, scope: Scope, deleted_at: datetime) -> Iterator[list[str]]:
        """印のない、``deleted_at`` までに作られた Project の根の SK を、ページごとに返す。

        1 ページは ``_TRANSACT_MAX`` 件まで（1 つのトランザクションに収まる）。受付の直前に
        作った Project も対象に入るよう、強い整合性で読む（要件 7.4）。
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self._pk(scope))
            & Key("SK").begins_with(keys.PROJECT_SK_PREFIX),
            "ProjectionExpression": "PK, SK, deleted_at, created_at",
            "ConsistentRead": True,
            "Limit": _TRANSACT_MAX,
        }
        while True:
            response = self._table.query(**kwargs)
            targets: list[str] = []
            for item in response.get("Items", []):
                if "deleted_at" in item:
                    continue
                created = _opt_dt(item.get("created_at"))
                if created is not None and created > deleted_at:
                    continue
                targets.append(str(item["SK"]))
            if targets:
                yield targets
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return
            kwargs["ExclusiveStartKey"] = last_key

    def _owner_marks(self, scope: Scope, sks: Sequence[str], cutoff: str) -> list[dict[str, Any]]:
        """Project の根に削除の印を付ける Update の一覧（印があれば上書きしない）。"""
        return [
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": {"PK": self._pk(scope), "SK": sk},
                    "UpdateExpression": "SET deleted_at = if_not_exists(deleted_at, :d)",
                    "ConditionExpression": "attribute_exists(PK)",
                    "ExpressionAttributeValues": {":d": cutoff},
                }
            }
            for sk in sks
        ]

    def mark_candidates_hidden(
        self, scope: Scope, project_id: str, candidate_ids: Sequence[str], *, hidden_at: datetime
    ) -> int:
        """Content_Policy の違反で除いた Candidate に、論理削除と同じ ``deleted_at`` を立てる。
        別の API_Client・Owner・Project の Candidate と、存在しない Candidate は無視する。
        """
        marked = 0
        for candidate_id in candidate_ids:
            response = self._table.query(
                IndexName=keys.GSI1_NAME,
                KeyConditionExpression=Key("GSI1PK").eq(keys.candidate_gsi1_pk(candidate_id)),
            )
            for item in response.get("Items", []):
                if item.get("PK") != self._pk(scope) or item.get("project_id") != project_id:
                    continue
                if "deleted_at" in item:
                    continue
                try:
                    self._table.update_item(
                        Key={"PK": item["PK"], "SK": item["SK"]},
                        UpdateExpression="SET deleted_at = :d",
                        ConditionExpression=_ALIVE,
                        ExpressionAttributeValues={":d": _iso(hidden_at)},
                    )
                except ClientError as error:
                    if (
                        error.response.get("Error", {}).get("Code")
                        != "ConditionalCheckFailedException"
                    ):
                        raise
                    continue
                marked += 1
        return marked

    # ------------------------------------------------------------------ 生成の材料

    def load_context_sources(
        self, scope: Scope, project_id: str, event_id: str | None
    ) -> ContextSources | None:
        try:
            return self._load_context_sources(scope, project_id, event_id)
        except (ClientError, BotoCoreError) as error:
            raise StorageUnavailableError("Info と Document を読めませんでした") from error

    def _load_context_sources(
        self, scope: Scope, project_id: str, event_id: str | None
    ) -> ContextSources | None:
        project_root = self._get_root(scope, keys.project_sk(project_id))
        if project_root is None:
            return None
        event: Event | None = None
        if event_id is not None:
            event_root = self._get_root(scope, keys.event_sk(project_id, event_id))
            if event_root is None:
                return None
            event = _event_from_item(event_root)

        def infos(owner_event: str | None) -> tuple[InfoItem, ...]:
            prefix = keys.info_prefix(project_id, owner_event)
            return tuple(_info_from_item(i) for i in self._query_all(scope, prefix))

        def documents(owner_event: str | None) -> tuple[Document, ...]:
            prefix = keys.document_prefix(project_id, owner_event)
            return tuple(_document_from_item(i) for i in self._query_all(scope, prefix))

        return ContextSources(
            project=_project_from_item(project_root),
            event=event,
            project_info=infos(None),
            event_info=() if event_id is None else infos(event_id),
            project_documents=documents(None),
            event_documents=() if event_id is None else documents(event_id),
        )


def _contains_all(tags: Sequence[str]) -> Any | None:
    """索引の ``tags``（文字列集合）がすべての Tag を含む、というフィルタ。なければ None。"""
    expression: Any | None = None
    for tag in tags:
        condition = Attr("tags").contains(tag)
        expression = condition if expression is None else expression & condition
    return expression
