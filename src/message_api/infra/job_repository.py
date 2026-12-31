"""JobRepository の DynamoDB 実装（Project 配下の Generation_Job と Candidate）。

キーは ``infra/keys.py``。Job の SK は ``PD#<pid>#JOB#<created_at>#<job_id>``、Candidate の SK は
``PD#<pid>#CAND#<created_at>#<candidate_id>``。ID による取得は GSI1 で引き、取得後に
``PK``（API_Client と Owner）と ``project_id`` が呼び出し元の指定と一致することを確かめる。
重複の回避に使う比較対象は、GSI2（``<opk>#P#<pid>#E#<eid または ->``）で引く。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from boto3.dynamodb.conditions import Attr, Key

from message_api.app.ports import CandidateRecord, Page, StoredCandidate
from message_api.domain.enums import GenerationMode
from message_api.domain.models import Candidate, GenerationJob, Scope
from message_api.infra import keys
from message_api.infra.cursor_codec import conditions_hash, decode_cursor, encode_cursor

# 検索で 1 回の Query が読む項目数の上限（フィルタ前の件数）
_SEARCH_READ_LIMIT = 100
_MAX_PAGE_SIZE = 100
_MAX_KEYWORD_LENGTH = 200
_KEY_ATTRIBUTES = ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
_SEARCH_OPERATION = "search_candidates"
# Job の Candidate を探す作成日時の幅。Candidate は、Job の作成日時から 1 マイクロ秒ずつずらした
# 作成日時で保存する（app/job_creation.py の _settle_success）ので、この幅の中に必ず入る
_JOB_CANDIDATE_WINDOW = timedelta(seconds=1)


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


class DynamoJobRepository:
    """単一テーブルに Generation_Job と Candidate を保存・取得する。

    ``table`` は boto3 の Table リソース。テーブル名とクライアントは呼び出し側が注入する。
    ``cursor_secret`` は、履歴の検索カーソルの HMAC-SHA256 署名鍵（検索を使うときに必要）。
    """

    def __init__(self, table: Any, *, cursor_secret: bytes | None = None) -> None:
        self._table = table
        self._cursor_secret = cursor_secret

    def put_job(self, scope: Scope, job: GenerationJob, *, ttl_days: int) -> None:
        # 同じ Job_ID は SK（created_at と job_id）が同じになるので、上書きで状態更新になる
        item: dict[str, Any] = {
            **_to_dynamo(job.to_dict()),
            **keys.job_keys(
                scope.client_id, scope.owner_id, job.project_id, job.job_id, job.created_at
            ),
            "client_id": scope.client_id,
            "ttl": keys.compute_ttl(job.created_at, ttl_days),
        }
        self._table.put_item(Item=item)

    def put_candidates(
        self,
        scope: Scope,
        project_id: str,
        job_id: str,
        candidates: Sequence[Candidate],
        *,
        event_id: str | None,
        platform: str,
        generation_mode: GenerationMode,
        created_at: datetime,
        ttl_days: int,
    ) -> None:
        ttl = keys.compute_ttl(created_at, ttl_days)
        with self._table.batch_writer() as batch:
            for candidate in candidates:
                item: dict[str, Any] = {
                    **_to_dynamo(candidate.to_dict()),
                    **keys.candidate_keys(
                        scope.client_id,
                        scope.owner_id,
                        project_id,
                        candidate.candidate_id,
                        created_at,
                        event_id,
                    ),
                    "client_id": scope.client_id,
                    "owner_id": scope.owner_id,
                    "project_id": project_id,
                    "job_id": job_id,
                    "platform": platform,
                    "generation_mode": generation_mode.value,
                    "created_at": keys.format_created_at(created_at),
                    "ttl": ttl,
                }
                if event_id:
                    item["event_id"] = event_id
                batch.put_item(Item=item)

    def get_job(self, scope: Scope, project_id: str, job_id: str) -> GenerationJob | None:
        item = self._get_by_gsi1(keys.job_gsi1_pk(job_id), scope, project_id)
        if item is None:
            return None
        return GenerationJob.from_dict(self._payload(item))

    def get_candidate(
        self, scope: Scope, project_id: str, candidate_id: str
    ) -> StoredCandidate | None:
        item = self._get_by_gsi1(keys.candidate_gsi1_pk(candidate_id), scope, project_id)
        if item is None:
            return None
        return self._to_stored_candidate(item)

    def list_job_candidates(
        self,
        scope: Scope,
        project_id: str,
        job_id: str,
        *,
        created_at: datetime | None = None,
    ) -> list[StoredCandidate]:
        # 方式: Owner の PK の中で、SK が Project の Candidate の接頭辞で始まる項目を Query し、
        # job_id と論理削除の有無は FilterExpression で絞る。Job の作成日時（created_at）が
        # 分かるときは、SK の範囲を Job の Candidate が入る幅（_JOB_CANDIDATE_WINDOW）に狭め、
        # 読む量を Project の履歴全体ではなく Job の前後だけにする。SK は created_at 順なので、
        # 返る順序がそのまま作成順になる。直前に保存した Candidate も読めるよう、強い整合性で
        # 読む。Query は 1 回 1MB までなので、続きを読む。
        prefix = keys.project_candidate_prefix(project_id)
        if created_at is None:
            sk_condition = Key("SK").begins_with(prefix)
        else:
            lower = prefix + keys.format_created_at(created_at)
            upper = prefix + keys.format_created_at(created_at + _JOB_CANDIDATE_WINDOW) + "$"
            sk_condition = Key("SK").between(lower, upper)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(
                keys.owner_partition_key(scope.client_id, scope.owner_id)
            )
            & sk_condition,
            "FilterExpression": Attr("job_id").eq(job_id) & Attr("deleted_at").not_exists(),
            "ScanIndexForward": True,
            "ConsistentRead": True,
        }
        return [self._to_stored_candidate(item) for item in self._query_all(kwargs)]

    def list_comparison_candidates(
        self, scope: Scope, project_id: str, event_id: str | None, *, limit: int
    ) -> list[StoredCandidate]:
        """GSI2 で同じ Project と Event の Candidate を新しい順に最大 limit 件返す。

        GSI2 の PK に API_Client、Owner、Project、Event を含むので他者の項目は入らないが、
        項目の属性も確かめる。論理削除済みは除く。
        """
        if limit < 1:
            return []
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": keys.GSI2_NAME,
            "KeyConditionExpression": Key("GSI2PK").eq(
                keys.project_gsi2_pk(scope.client_id, scope.owner_id, project_id, event_id)
            ),
            "FilterExpression": Attr("deleted_at").not_exists(),
            "ScanIndexForward": False,
        }
        while len(items) < limit:
            response = self._table.query(**kwargs)
            for item in response.get("Items", []):
                if (
                    item.get("client_id") == scope.client_id
                    and item.get("owner_id") == scope.owner_id
                    and item.get("project_id") == project_id
                ):
                    items.append(item)
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                break
            kwargs["ExclusiveStartKey"] = last_key
        return [self._to_stored_candidate(item) for item in items[:limit]]

    def list_candidates_for_jobs(
        self, scope: Scope, project_id: str, job_ids: Sequence[str], *, limit: int
    ) -> list[StoredCandidate]:
        found: list[StoredCandidate] = []
        for job_id in dict.fromkeys(job_ids):
            # Job の作成日時で Candidate を読む範囲を狭める。Job が見つからなければ（保持期間を
            # 過ぎて消えたなど）、Project の Candidate 全体から job_id で探す
            job = self.get_job(scope, project_id, job_id)
            created_at = None if job is None else job.created_at
            found.extend(self.list_job_candidates(scope, project_id, job_id, created_at=created_at))
        # 作成日時が同じなら Candidate_ID の降順（GSI2 の SK の並びと同じ）
        found.sort(key=lambda s: (s.created_at, s.candidate.candidate_id), reverse=True)
        return found[: max(limit, 0)]

    def search_candidates(
        self,
        scope: Scope,
        project_id: str,
        *,
        event_id: str | None = None,
        platform: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        keyword: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page[CandidateRecord]:
        """Project の生成履歴を作成日時の新しい順に検索する。

        方式: Owner の PK 上で SK が ``PD#<pid>#CAND#`` で始まる項目を ``ScanIndexForward=False`` で
        Query する。SK は作成日時と Candidate_ID を含むので、同時刻でも順序は常に同じになる。
        作成日時の範囲は SK の範囲条件で、Event・Platform・キーワード・論理削除は
        FilterExpression で絞る。キーワードは本文だけを対象にする。フィルタで 1 回の Query が
        ``limit`` 件に満たないことがあるので、``limit + 1`` 件に達するか最後まで読み切るまで
        ``LastEvaluatedKey`` をたどる。
        """
        if not 1 <= limit <= _MAX_PAGE_SIZE:
            raise ValueError("limit は 1 以上 100 以下にしてください")
        if keyword is not None and not 1 <= len(keyword) <= _MAX_KEYWORD_LENGTH:
            raise ValueError("keyword は 1 文字以上 200 文字以下にしてください")
        for value in (created_from, created_to):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("作成日時の範囲にはタイムゾーンが必要です")
        if created_from is not None and created_to is not None and created_to < created_from:
            raise ValueError("作成日時の範囲の終了日時は開始日時以降にしてください")
        from_text = None if created_from is None else keys.format_created_at(created_from)
        to_text = None if created_to is None else keys.format_created_at(created_to)
        cond_hash = conditions_hash(
            _SEARCH_OPERATION, project_id, event_id, platform, from_text, to_text, keyword
        )
        partition_key = keys.owner_partition_key(scope.client_id, scope.owner_id)
        prefix = keys.project_candidate_prefix(project_id)
        start_sk: str | None = None
        if cursor is not None:
            start_sk = decode_cursor(
                self._secret(), cursor, scope.client_id, scope.owner_id, cond_hash, prefix
            )
        # SK は <接頭辞><日時>#<ID>。終了日時の上限は '#' の次の文字 '$' を付けて同時刻を含める
        lower = prefix + (from_text or "")
        upper = prefix + ((to_text + "$") if to_text else "\uffff")
        filter_expression = Attr("deleted_at").not_exists()
        if event_id is not None:
            filter_expression &= Attr("event_id").eq(event_id)
        if platform is not None:
            filter_expression &= Attr("platform").eq(platform)
        if keyword is not None:
            filter_expression &= Attr("body").contains(keyword)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(partition_key) & Key("SK").between(lower, upper),
            "FilterExpression": filter_expression,
            "ScanIndexForward": False,
            "Limit": _SEARCH_READ_LIMIT,
            # 生成の直後の履歴の検索にも、保存した Candidate が入るよう強い整合性で読む
            "ConsistentRead": True,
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
        page_items = matched[:limit]
        next_cursor = None
        if len(matched) > limit:
            next_cursor = encode_cursor(
                self._secret(),
                page_items[-1]["SK"],
                scope.client_id,
                scope.owner_id,
                cond_hash,
            )
        return Page(
            items=tuple(self._to_record(item) for item in page_items), next_cursor=next_cursor
        )

    def _secret(self) -> bytes:
        if not self._cursor_secret:
            raise RuntimeError("カーソルの署名鍵（cursor_secret）が設定されていません")
        return self._cursor_secret

    def _query_all(self, kwargs: dict[str, Any]) -> list[dict[str, Any]]:
        """Query を最後のページまで読む。"""
        items: list[dict[str, Any]] = []
        while True:
            response = self._table.query(**kwargs)
            items.extend(response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return items
            kwargs["ExclusiveStartKey"] = last_key

    def _get_by_gsi1(self, gsi1_pk: str, scope: Scope, project_id: str) -> dict[str, Any] | None:
        """GSI1 で 1 件引き、別の API_Client・Owner・Project の項目と論理削除済みは None にする。"""
        response = self._table.query(
            IndexName=keys.GSI1_NAME,
            KeyConditionExpression=Key("GSI1PK").eq(gsi1_pk),
        )
        partition_key = keys.owner_partition_key(scope.client_id, scope.owner_id)
        for item in response.get("Items", []):
            if item.get("PK") != partition_key or item.get("project_id") != project_id:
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
        mode = payload.get("generation_mode")
        return StoredCandidate(
            candidate=Candidate.from_dict(payload),
            client_id=payload["client_id"],
            owner_id=payload["owner_id"],
            project_id=payload["project_id"],
            job_id=payload["job_id"],
            platform=payload["platform"],
            generation_mode=None if mode is None else GenerationMode(mode),
            created_at=datetime.fromisoformat(payload["created_at"]),
            event_id=payload.get("event_id"),
        )

    def _to_record(self, item: dict[str, Any]) -> CandidateRecord:
        stored = self._to_stored_candidate(item)
        return CandidateRecord(
            candidate_id=stored.candidate.candidate_id,
            job_id=stored.job_id,
            project_id=stored.project_id,
            event_id=stored.event_id,
            body=stored.candidate.body,
            generation_mode=stored.generation_mode,
            platform=stored.platform,
            created_at=stored.created_at,
        )
