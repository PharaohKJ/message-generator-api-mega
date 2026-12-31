"""停滞した Generation_Job の回収ワーカー（要件 24.8）。

アベイラビリティゾーンの停止などで、API_Client が接続を切った後も processing（または
queued）のまま残った Generation_Job を、Sync_Timeout を過ぎてから 5 分以内に
failed（error_code=timeout、retryable=true）にする。EventBridge Scheduler が
5 分ごとに起動する。削除ワーカー（タスク 10.1）とは別の Lambda である。

sync の Generation_Job は、通常は要件 16.5 により API ハンドラが Sync_Timeout で
failed にする。このワーカーは、それが行われなかった Job の取りこぼしを回収する。
回収の直前に生成が終わって終端になった Job を上書きしないよう、書き込み直前に
最新の状態を読み直して確かめる（完全な排他ではない。取りこぼしや競合は初版では許容する）。
保持期間（ttl）は、元の項目の値から日数を求めて保つ。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr

from message_api.domain.enums import ErrorCode, JobStatus
from message_api.domain.errors import build_error
from message_api.domain.job_state import mark_failed
from message_api.domain.models import GenerationJob, Scope
from message_api.infra import keys
from message_api.infra.job_repository import DynamoJobRepository, _from_dynamo

logger = logging.getLogger(__name__)

# 回収までの猶予の既定値。0 秒にして、判定の閾値を Sync_Timeout そのものにする。
# 回収ワーカーは 5 分ごとに起動するので、Sync_Timeout を過ぎた Job は次の起動までの
# 最長 5 分で回収される（要件 24.8 の「Sync_Timeout を過ぎてから 5 分以内」）。
# 猶予に 5 分を足すと最長 10 分になり、要件を満たさない。
DEFAULT_GRACE = timedelta(0)

# 環境変数
ENV_TABLE_NAME = "TABLE_NAME"
ENV_SYNC_TIMEOUT = "SYNC_TIMEOUT_SECONDS"
DEFAULT_SYNC_TIMEOUT_SECONDS = 25
# 元の保持期間が読めないときに使う日数（API_Client の既定。要件 21.3）
DEFAULT_TTL_DAYS = 365

TIMEOUT_MESSAGE = "処理が時間内に完了しませんでした"

_SECONDS_PER_DAY = 24 * 60 * 60


@dataclass(frozen=True)
class StaleCandidate:
    """回収の候補。Job と、書き戻しに必要なキーの情報。"""

    job: GenerationJob
    scope: Scope
    ttl_days: int


def find_stale_jobs(
    jobs: Iterable[GenerationJob],
    now: datetime,
    sync_timeout_seconds: float,
    grace: timedelta = DEFAULT_GRACE,
) -> list[GenerationJob]:
    """processing または queued のまま、作成から Sync_Timeout + grace を過ぎた Job を返す。

    ``grace`` の既定は 0 秒。5 分ごとの起動で、Sync_Timeout を過ぎてから最長 5 分で
    回収できる（要件 24.8）。終端状態（succeeded、failed）の Job は対象にしない。
    """
    threshold = timedelta(seconds=sync_timeout_seconds) + grace
    return [
        job
        for job in jobs
        if job.status in (JobStatus.PROCESSING, JobStatus.QUEUED)
        and now - job.created_at > threshold
    ]


def list_stale_candidates(table: Any) -> list[StaleCandidate]:
    """processing または queued の Job を Scan で取り出す。

    初版の規模では Scan で足りる。件数が増えたら、状態を索引に持つ GSI
    （例: GSI3PK=状態、GSI3SK=作成日時）に置き換える（将来の検討）。
    論理削除済み（deleted_at あり）の Job は回収しない。
    """
    filter_expression = (
        Attr("SK").contains(keys.JOB_SK_MARKER)
        & Attr("status").is_in([JobStatus.PROCESSING.value, JobStatus.QUEUED.value])
        & Attr("deleted_at").not_exists()
    )
    items: list[dict[str, Any]] = []
    kwargs: dict[str, Any] = {"FilterExpression": filter_expression}
    while True:
        response = table.scan(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key
    # Info の key に ``#JOB#`` が含まれるものを除くため、Job の項目の形（entity の属性がなく、
    # job_id と project_id を持つ）を確かめる
    return [_to_candidate(item) for item in items if _is_job_item(item)]


def _is_job_item(item: dict[str, Any]) -> bool:
    return (
        str(item.get("SK", "")).startswith("PD#")
        and "job_id" in item
        and "project_id" in item
        and "status" in item
    )


def _to_candidate(item: dict[str, Any]) -> StaleCandidate:
    payload = _from_dynamo(item)
    job = GenerationJob.from_dict(DynamoJobRepository._payload(item))
    ttl = payload.get("ttl")
    if ttl is None:
        ttl_days = DEFAULT_TTL_DAYS
    else:
        # 元の保持期間を保つ（ttl は created_at + 保持日数）
        ttl_days = max(0, round((int(ttl) - job.created_at.timestamp()) / _SECONDS_PER_DAY))
    return StaleCandidate(
        job=job,
        scope=Scope(payload["client_id"], job.owner_id),
        ttl_days=ttl_days,
    )


def reap(
    repo: DynamoJobRepository,
    now: datetime,
    *,
    candidates: Sequence[StaleCandidate],
    sync_timeout_seconds: float,
    grace: timedelta = DEFAULT_GRACE,
    get_latest: Callable[[StaleCandidate], GenerationJob | None] | None = None,
) -> list[str]:
    """停滞した Job を failed（timeout、retryable=true）にして保存し、回収した Job_ID を返す。

    ``candidates`` は ``list_stale_candidates`` の結果。``get_latest`` を渡すと、書き込み直前に
    最新の Job を読み直し、すでに終端になっていれば回収しない（生成の完了との競合を避ける）。
    """
    stale_ids = {
        job.job_id
        for job in find_stale_jobs(
            (c.job for c in candidates), now, sync_timeout_seconds, grace=grace
        )
    }
    reaped: list[str] = []
    for candidate in candidates:
        job = candidate.job
        if job.job_id not in stale_ids:
            continue
        if get_latest is not None:
            latest = get_latest(candidate)
            if latest is None or latest.status not in (JobStatus.PROCESSING, JobStatus.QUEUED):
                continue
            job = latest
        error = build_error(ErrorCode.TIMEOUT, TIMEOUT_MESSAGE, job_id=job.job_id)
        failed = mark_failed(job, now=now, error=error)
        repo.put_job(candidate.scope, failed, ttl_days=candidate.ttl_days)
        logger.warning("停滞した Generation_Job を failed にした: %s", job.job_id)
        reaped.append(job.job_id)
    return reaped


def lambda_handler(event: Any, context: Any) -> dict[str, Any]:
    """EventBridge Scheduler から 5 分ごとに呼ばれる。"""
    table = boto3.resource("dynamodb").Table(os.environ[ENV_TABLE_NAME])
    repo = DynamoJobRepository(table)
    sync_timeout = float(os.environ.get(ENV_SYNC_TIMEOUT, DEFAULT_SYNC_TIMEOUT_SECONDS))
    candidates = list_stale_candidates(table)

    def get_latest(candidate: StaleCandidate) -> GenerationJob | None:
        return repo.get_job(candidate.scope, candidate.job.project_id, candidate.job.job_id)

    reaped = reap(
        repo,
        datetime.now(UTC),
        candidates=candidates,
        sync_timeout_seconds=sync_timeout,
        get_latest=get_latest,
    )
    return {"reaped": len(reaped)}
