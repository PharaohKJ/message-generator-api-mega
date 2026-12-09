"""JobRepository の DynamoDB 実装。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from message_api.app.ports import (
    CandidatePage,
    CandidateRecord,
    InvalidCursorError,
    StoredCandidate,
)
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Candidate, GenerationJob
from message_api.infra import keys

# 検索で 1 回の Query が読む項目数の上限（フィルタ前の件数）
_SEARCH_READ_LIMIT = 100
_MAX_PAGE_SIZE = 100
_MAX_KEYWORD_LENGTH = 100
_KEY_ATTRIBUTES = ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")


def _to_dynamo(value: dict[str, Any]) -> dict[str, Any]:
    """dict を DynamoDB に書ける形にする（float は受け付けないので Decimal にする）。"""
    result: dict[str, Any] = json.loads(json.dumps(value), parse_float=Decimal)
    return result


def _from_dynamo(value: Any) -> Any:
    """DynamoDB から読んだ値の Decimal を int または float に戻す。"""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_from_dynamo(v) for v in value]
    return value


def _conditions_hash(
    platform: str | None,
    event_ref: str | None,
    created_from: str | None,
    created_to: str | None,
    keyword: str | None,
) -> str:
    """検索条件のハッシュ（カーソルを同じ条件の検索に結び付けるため）。"""
    canonical = json.dumps(
        [platform, event_ref, created_from, created_to, keyword],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class DynamoJobRepository:
    """単一テーブルに Generation_Job と Candidate を保存・取得する。

    ``table`` は boto3 の Table リソース。テーブル名とクライアントは呼び出し側が注入する。
    """

    def __init__(self, table: Any, *, cursor_secret: bytes | None = None) -> None:
        self._table = table
        # 検索カーソルの HMAC-SHA256 署名鍵。検索を使うときに必要
        self._cursor_secret = cursor_secret

    def put_job(self, client_id: str, owner_id: str, job: GenerationJob, *, ttl_days: int) -> None:
        # 同じ Job_ID は SK（created_at と job_id）が同じになるので、上書きで状態更新になる
        item: dict[str, Any] = {
            **_to_dynamo(job.to_dict()),
            **keys.job_keys(client_id, owner_id, job.job_id, job.created_at),
            "client_id": client_id,
            "ttl": keys.compute_ttl(job.created_at, ttl_days),
        }
        self._table.put_item(Item=item)

    def put_candidates(
        self,
        client_id: str,
        owner_id: str,
        job_id: str,
        candidates: Sequence[Candidate],
        *,
        event_ref: str | None,
        platform: str,
        created_at: datetime,
        ttl_days: int,
    ) -> None:
        ttl = keys.compute_ttl(created_at, ttl_days)
        with self._table.batch_writer() as batch:
            for candidate in candidates:
                item: dict[str, Any] = {
                    **_to_dynamo(candidate.to_dict()),
                    **keys.candidate_keys(
                        client_id, owner_id, candidate.candidate_id, created_at, event_ref
                    ),
                    "client_id": client_id,
                    "owner_id": owner_id,
                    "job_id": job_id,
                    "platform": platform,
                    "created_at": keys.format_created_at(created_at),
                    "ttl": ttl,
                }
                if event_ref:
                    item["event_ref"] = event_ref
                batch.put_item(Item=item)

    def get_job(self, job_id: str, client_id: str) -> GenerationJob | None:
        item = self._get_by_gsi1(keys.job_gsi1_pk(job_id), client_id)
        if item is None:
            return None
        return GenerationJob.from_dict(self._payload(item))

    def get_candidate(self, candidate_id: str, client_id: str) -> StoredCandidate | None:
        item = self._get_by_gsi1(keys.candidate_gsi1_pk(candidate_id), client_id)
        if item is None:
            return None
        return self._to_stored_candidate(item)

    def list_job_candidates(
        self, client_id: str, owner_id: str, job_id: str
    ) -> list[StoredCandidate]:
        # 方式: Owner の PK の中で SK が CAND# で始まる項目を Query し、job_id と
        # 論理削除の有無は FilterExpression で絞る。SK は created_at 順なので、
        # 返る順序がそのまま作成順になる。効率より正しさを優先し、GSI は使わない。
        # Query は 1 回 1MB までなので、LastEvaluatedKey がなくなるまで繰り返す。
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(keys.owner_partition_key(client_id, owner_id))
            & Key("SK").begins_with(keys.CANDIDATE_SK_PREFIX),
            "FilterExpression": Attr("job_id").eq(job_id) & Attr("deleted_at").not_exists(),
            "ScanIndexForward": True,
        }
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [self._to_stored_candidate(item) for item in items]

    def list_candidates_by_event_ref(
        self, client_id: str, owner_id: str, event_ref: str, *, limit: int
    ) -> list[StoredCandidate]:
        """GSI2 で同じ Event_Ref の Candidate を新しい順に最大 limit 件返す（要件 11.1）。

        GSI2 の PK に client_id・owner_id・event_ref を含むので他者の項目は入らないが、
        項目の client_id と owner_id も確かめる。論理削除済みは除く。
        """
        if limit < 1:
            return []
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": keys.GSI2_NAME,
            "KeyConditionExpression": Key("GSI2PK").eq(
                keys.event_gsi2_pk(client_id, owner_id, event_ref)
            ),
            "FilterExpression": Attr("deleted_at").not_exists(),
            "ScanIndexForward": False,
        }
        while len(items) < limit:
            response = self._table.query(**kwargs)
            for item in response.get("Items", []):
                if item.get("client_id") == client_id and item.get("owner_id") == owner_id:
                    items.append(item)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [self._to_stored_candidate(item) for item in items[:limit]]

    def list_candidates_for_jobs(
        self, client_id: str, owner_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        """指定した Job 群の Candidate を新しい順に最大 limit 件返す（要件 11.1）。"""
        found: list[StoredCandidate] = []
        for job_id in dict.fromkeys(job_ids):
            found.extend(self.list_job_candidates(client_id, owner_id, job_id))
        # 作成日時が同じなら Candidate_ID の降順（GSI2 の SK の並びと同じ）
        found.sort(key=lambda s: (s.created_at, s.candidate.candidate_id), reverse=True)
        return found[: max(limit, 0)]

    def search_candidates(
        self,
        client_id: str,
        owner_id: str,
        *,
        platform: str | None = None,
        event_ref: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        keyword: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> CandidatePage:
        """Message_History を作成日時の新しい順に検索する（要件 8）。

        方式: Owner の PK 上で SK が CAND# で始まる項目を ``ScanIndexForward=False`` で
        Query する。SK は作成日時と Candidate_ID を含むので、同時刻でも順序は常に同じになる。
        作成日時の範囲は SK の範囲条件で、Platform・Event_Ref・キーワード・論理削除は
        FilterExpression で絞る。Event_Ref は GSI2 を使わず Owner の PK 上でフィルタする
        （正しさを優先する）。キーワードは本文だけを対象にする。採用・不採用と手直し後の
        本文は Rails_App 側の管理で、Final_Text は Message_API に保存しないため。
        フィルタで 1 回の Query が ``limit`` 件に満たないことがあるので、``limit + 1`` 件に
        達するか最後まで読み切るまで ``LastEvaluatedKey`` をたどる。
        """
        if not owner_id:
            raise ValueError("owner_id は空にできません")
        if not 1 <= limit <= _MAX_PAGE_SIZE:
            raise ValueError("limit は 1 以上 100 以下にしてください")
        if keyword is not None and not 1 <= len(keyword) <= _MAX_KEYWORD_LENGTH:
            raise ValueError("keyword は 1 文字以上 100 文字以下にしてください")
        for value in (created_from, created_to):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("作成日時の範囲にはタイムゾーンが必要です")
        if created_from is not None and created_to is not None and created_to < created_from:
            raise ValueError("作成日時の範囲の終了日時は開始日時以降にしてください")

        from_text = None if created_from is None else keys.format_created_at(created_from)
        to_text = None if created_to is None else keys.format_created_at(created_to)
        conditions_hash = _conditions_hash(platform, event_ref, from_text, to_text, keyword)
        partition_key = keys.owner_partition_key(client_id, owner_id)

        start_sk: str | None = None
        if cursor is not None:
            start_sk = self._decode_cursor(cursor, client_id, owner_id, conditions_hash)

        # SK は CAND#<日時>#<ID>。終了日時の上限は '#' の次の文字 '$' を付けて同時刻を含める
        lower = keys.CANDIDATE_SK_PREFIX + (from_text or "")
        upper = keys.CANDIDATE_SK_PREFIX + ((to_text + "$") if to_text else "\uffff")
        filter_expression = Attr("deleted_at").not_exists()
        if platform is not None:
            filter_expression &= Attr("platform").eq(platform)
        if event_ref is not None:
            filter_expression &= Attr("event_ref").eq(event_ref)
        if keyword is not None:
            filter_expression &= Attr("body").contains(keyword)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(partition_key) & Key("SK").between(lower, upper),
            "FilterExpression": filter_expression,
            "ScanIndexForward": False,
            "Limit": _SEARCH_READ_LIMIT,
        }
        if start_sk is not None:
            kwargs["ExclusiveStartKey"] = {"PK": partition_key, "SK": start_sk}

        matched: list[dict[str, Any]] = []
        while len(matched) <= limit:
            response = self._table.query(**kwargs)
            matched.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key

        has_next = len(matched) > limit
        page_items = matched[:limit]
        next_cursor = None
        if has_next:
            next_cursor = self._encode_cursor(
                page_items[-1]["SK"], client_id, owner_id, conditions_hash
            )
        job_modes: dict[str, GenerationMode | None] = {}
        job_events: dict[str, str | None] = {}
        records = tuple(
            self._to_record(item, client_id, job_modes, job_events) for item in page_items
        )
        return CandidatePage(items=records, next_cursor=next_cursor)

    def _to_record(
        self,
        item: dict[str, Any],
        client_id: str,
        job_modes: dict[str, GenerationMode | None],
        job_events: dict[str, str | None],
    ) -> CandidateRecord:
        """検索結果の項目を CandidateRecord にする。

        Generation_Mode とイベント名は Candidate に保存していないので、Job を引いて補う
        （既存の保存処理は変えない）。同じ Job は 1 回の検索で 1 度だけ引く。
        """
        job_id = item["job_id"]
        if job_id not in job_modes:
            job_item = self._get_by_gsi1(keys.job_gsi1_pk(job_id), client_id)
            if job_item is None:
                job_modes[job_id] = None
                job_events[job_id] = None
            else:
                job = GenerationJob.from_dict(self._payload(job_item))
                job_modes[job_id] = job.generation_mode
                info = job.input.event_info
                job_events[job_id] = None if info is None else info.event_name
        return CandidateRecord(
            candidate_id=item["candidate_id"],
            job_id=job_id,
            body=item["body"],
            generation_mode=job_modes[job_id],
            platform=item["platform"],
            event_name=job_events[job_id],
            event_ref=item.get("event_ref"),
            created_at=datetime.fromisoformat(item["created_at"]),
        )

    def _sign(self, data: bytes) -> bytes:
        if not self._cursor_secret:
            raise RuntimeError("カーソルの署名鍵（cursor_secret）が設定されていません")
        return hmac.new(self._cursor_secret, data, hashlib.sha256).digest()

    def _encode_cursor(self, sk: str, client_id: str, owner_id: str, conditions_hash: str) -> str:
        """カーソルを ``<payload の base64url>.<HMAC-SHA256 署名の base64url>`` にする。"""
        payload = json.dumps(
            {"sk": sk, "c": client_id, "o": owner_id, "h": conditions_hash},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        body = base64.urlsafe_b64encode(payload).rstrip(b"=")
        signature = base64.urlsafe_b64encode(self._sign(body)).rstrip(b"=")
        return f"{body.decode()}.{signature.decode()}"

    def _decode_cursor(
        self, cursor: str, client_id: str, owner_id: str, conditions_hash: str
    ) -> str:
        """カーソルを検証して位置（SK）を返す。不正なら InvalidCursorError。"""
        try:
            body_text, signature_text = cursor.split(".")
            body = body_text.encode("ascii")
            signature = base64.urlsafe_b64decode(signature_text + "=" * (-len(signature_text) % 4))
            if not hmac.compare_digest(signature, self._sign(body)):
                raise InvalidCursorError("カーソルの署名が正しくありません")
            payload = json.loads(base64.urlsafe_b64decode(body_text + "=" * (-len(body_text) % 4)))
            sk = payload["sk"]
            if (
                not isinstance(sk, str)
                or not sk.startswith(keys.CANDIDATE_SK_PREFIX)
                or payload["c"] != client_id
                or payload["o"] != owner_id
                or payload["h"] != conditions_hash
            ):
                raise InvalidCursorError("カーソルがこの検索のものではありません")
        except InvalidCursorError:
            raise
        except (ValueError, KeyError, TypeError, binascii.Error, UnicodeError) as error:
            raise InvalidCursorError("カーソルの形式が正しくありません") from error
        return sk

    def mark_owner_deleted(
        self,
        client_id: str,
        owner_id: str,
        *,
        deleted_at: datetime,
        as_of: datetime | None = None,
    ) -> int:
        """API_Client と Owner_ID の組に属する Job と Candidate に deleted_at を立てる。

        ``as_of``（受付の時点。省略時は deleted_at）までに作成された項目だけが対象で、
        それより後に作られた項目には触れない。SK の作成日時は固定幅の UTC 文字列なので、
        文字列の比較がそのまま時刻の比較になる。すでに印のある項目は数えず、印も上書きしない。
        対象がなくても例外にせず 0 を返す（要件 21.9）。
        """
        cutoff = keys.format_created_at(as_of if as_of is not None else deleted_at)
        marked_at = keys.format_created_at(deleted_at)
        partition_key = keys.owner_partition_key(client_id, owner_id)
        marked = 0
        for prefix in (keys.JOB_SK_PREFIX, keys.CANDIDATE_SK_PREFIX):
            for item in self._query_owner_items(partition_key, prefix):
                created = item["SK"][len(prefix) : len(prefix) + len(cutoff)]
                if created > cutoff or "deleted_at" in item:
                    continue
                if self._set_deleted_at(item["PK"], item["SK"], marked_at):
                    marked += 1
        return marked

    def mark_candidates_hidden(
        self,
        client_id: str,
        owner_id: str,
        candidate_ids: Sequence[str],
        *,
        hidden_at: datetime,
    ) -> int:
        """Content_Policy の違反で除いた Candidate を「存在しないもの」にする（要件 13.8）。

        論理削除と同じ ``deleted_at`` を使う。別の API_Client や Owner の Candidate、
        存在しない Candidate は無視する。印を付けた件数を返す。
        """
        marked_at = keys.format_created_at(hidden_at)
        marked = 0
        for candidate_id in candidate_ids:
            response = self._table.query(
                IndexName=keys.GSI1_NAME,
                KeyConditionExpression=Key("GSI1PK").eq(keys.candidate_gsi1_pk(candidate_id)),
            )
            for item in response.get("Items", []):
                if item.get("client_id") != client_id or item.get("owner_id") != owner_id:
                    continue
                if "deleted_at" in item:
                    continue
                if self._set_deleted_at(item["PK"], item["SK"], marked_at):
                    marked += 1
        return marked

    def _query_owner_items(self, partition_key: str, sk_prefix: str) -> list[dict[str, Any]]:
        """Owner の PK の中で SK が接頭辞で始まる項目のキーを、最後のページまで集める。"""
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(partition_key)
            & Key("SK").begins_with(sk_prefix),
            "ProjectionExpression": "PK, SK, deleted_at",
        }
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return items

    def _set_deleted_at(self, pk: str, sk: str, marked_at: str) -> bool:
        """項目に deleted_at を立てる。すでに立っていた（並行した削除）場合は False。"""
        try:
            self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="SET deleted_at = :d",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(deleted_at)",
                ExpressionAttributeValues={":d": marked_at},
            )
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def _get_by_gsi1(self, gsi1_pk: str, client_id: str) -> dict[str, Any] | None:
        """GSI1 で 1 件引き、他の API_Client の項目と論理削除済みの項目は None にする。"""
        response = self._table.query(
            IndexName=keys.GSI1_NAME,
            KeyConditionExpression=Key("GSI1PK").eq(gsi1_pk),
        )
        for item in response.get("Items", []):
            if item.get("client_id") != client_id:
                continue
            if "deleted_at" in item:
                continue
            result: dict[str, Any] = item
            return result
        return None

    @staticmethod
    def _payload(item: dict[str, Any]) -> dict[str, Any]:
        """キー属性を除き、Decimal を戻した dict にする。"""
        converted: dict[str, Any] = _from_dynamo(item)
        return {k: v for k, v in converted.items() if k not in _KEY_ATTRIBUTES}

    def _to_stored_candidate(self, item: dict[str, Any]) -> StoredCandidate:
        payload = self._payload(item)
        return StoredCandidate(
            candidate=Candidate.from_dict(payload),
            client_id=payload["client_id"],
            owner_id=payload["owner_id"],
            job_id=payload["job_id"],
            platform=payload["platform"],
            created_at=datetime.fromisoformat(payload["created_at"]),
            event_ref=payload.get("event_ref"),
        )
