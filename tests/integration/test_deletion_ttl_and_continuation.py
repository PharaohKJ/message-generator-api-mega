"""削除の結合テスト（要件 21.5、21.6、21.10）。moto の DynamoDB に対して実行する。

test_deletion_worker.py の補完として、次を確かめる。

- DynamoDB TTL を最終手段として併用する設定（TTL 属性名 ``ttl`` と、項目の値）
- 期限切れ・Owner 単位の削除の境界（24 時間の期限の報告、受付時点の queued／processing を含むこと）
- 期限内に終わらないときの継続（打ち切りと、次の起動での再開、期限超過の報告）
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest

from message_api.domain.api_client import ApiClientConfig
from message_api.domain.enums import JobStatus
from message_api.domain.models import GenerationJob
from message_api.infra import keys
from message_api.infra.api_client_store import DynamoApiClientStore
from message_api.infra.job_repository import DynamoJobRepository
from message_api.workers.deletion_worker import (
    DEFAULT_STOP_MARGIN_MS,
    lambda_handler,
    sweep,
)
from tests.integration.test_job_repository import CLIENT, OWNER, make_candidate, make_job

NOW = datetime(2025, 6, 1, 0, 0, 0, tzinfo=UTC)
RETENTION_DAYS = 30
DATA_STACK = Path(__file__).resolve().parents[2] / "cdk" / "stacks" / "data_stack.py"


def _save(
    repo: DynamoJobRepository,
    job_id: str,
    created: datetime,
    *,
    owner: str = OWNER,
    status: JobStatus = JobStatus.SUCCEEDED,
    candidates: int = 1,
    body: str = "本文",
    ttl_days: int = RETENTION_DAYS,
) -> None:
    job = GenerationJob(
        **{**make_job(job_id, created).__dict__, "status": status, "owner_id": owner}
    )
    repo.put_job(CLIENT, owner, job, ttl_days=ttl_days)
    repo.put_candidates(
        CLIENT,
        owner,
        job_id,
        [make_candidate(f"{job_id}-c{i}", body=body) for i in range(candidates)],
        event_ref=None,
        platform="x",
        created_at=created,
        ttl_days=ttl_days,
    )


def _data_item_count(table: Any) -> int:
    count = 0
    kwargs: dict[str, Any] = {"ProjectionExpression": "PK, SK"}
    while True:
        response = table.scan(**kwargs)
        count += sum(
            1
            for i in response["Items"]
            if i["SK"].startswith((keys.JOB_SK_PREFIX, keys.CANDIDATE_SK_PREFIX))
        )
        if "LastEvaluatedKey" not in response:
            return count
        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]


# --- DynamoDB TTL の併用（要件 21.5） ---------------------------------------------------


def test_cdk_enables_ttl_on_the_attribute_the_repository_writes() -> None:
    """CDK のテーブル定義の TTL 属性名が、リポジトリの書く属性名 ``ttl`` と一致する。"""
    assert 'time_to_live_attribute="ttl"' in DATA_STACK.read_text(encoding="utf-8")


def test_items_carry_ttl_equal_to_retention_expiry(table, repo) -> None:  # noqa: F811
    created = NOW - timedelta(days=1)
    _save(repo, "job-1", created)
    expected = int((created + timedelta(days=RETENTION_DAYS)).timestamp())
    stored = [
        i
        for i in table.scan()["Items"]
        if i["SK"].startswith((keys.JOB_SK_PREFIX, keys.CANDIDATE_SK_PREFIX))
    ]
    assert len(stored) == 2  # Job と Candidate
    assert {int(i["ttl"]) for i in stored} == {expected}


def test_table_accepts_ttl_setting_and_sweep_still_deletes_first(table, repo) -> None:  # noqa: F811
    """TTL を有効にしたテーブルで、掃き取りは TTL に頼らず期限切れを消す。"""
    client = boto3.client("dynamodb", region_name="ap-northeast-1")
    client.update_time_to_live(
        TableName=table.name,
        TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"},
    )
    described = client.describe_time_to_live(TableName=table.name)["TimeToLiveDescription"]
    assert described["TimeToLiveStatus"] in ("ENABLED", "ENABLING")
    assert described["AttributeName"] == "ttl"

    DynamoApiClientStore(table).put_client(
        ApiClientConfig(client_id=CLIENT, retention_days=RETENTION_DAYS)
    )
    _save(repo, "job-expired", NOW - timedelta(days=RETENTION_DAYS, hours=1))
    # TTL による削除はここでは起きない。掃き取りが消す
    assert _data_item_count(table) == 2
    sweep(table, NOW)
    assert _data_item_count(table) == 0


def test_ttl_is_not_earlier_than_sweep_expiry_after_retention_change(table, repo) -> None:  # noqa: F811
    """保持期間を短くしても、項目の TTL は書いた時点の値のまま。消すのは掃き取りの役目。"""
    created = NOW - timedelta(days=10)
    _save(repo, "job-1", created, ttl_days=RETENTION_DAYS)
    DynamoApiClientStore(table).put_client(ApiClientConfig(client_id=CLIENT, retention_days=5))
    sweep(table, NOW)
    assert _data_item_count(table) == 0  # 現在の設定（5 日）に従い、TTL より先に消える


# --- 期限切れ（要件 21.5） ---------------------------------------------------------------


def test_expired_job_and_all_its_candidates_are_deleted(table, repo) -> None:  # noqa: F811
    DynamoApiClientStore(table).put_client(
        ApiClientConfig(client_id=CLIENT, retention_days=RETENTION_DAYS)
    )
    _save(repo, "job-expired", NOW - timedelta(days=RETENTION_DAYS, minutes=1), candidates=3)
    _save(
        repo, "job-live", NOW - timedelta(days=RETENTION_DAYS) + timedelta(minutes=1), candidates=3
    )
    result = sweep(table, NOW)
    assert result.deleted_expired == 4  # Job 1 + Candidate 3
    assert result.overdue == 0
    assert repo.get_job("job-expired", CLIENT) is None
    assert all(repo.get_candidate(f"job-expired-c{i}", CLIENT) is None for i in range(3))
    assert repo.get_job("job-live", CLIENT) is not None
    assert all(repo.get_candidate(f"job-live-c{i}", CLIENT) is not None for i in range(3))


def test_sweep_is_idempotent(table, repo) -> None:  # noqa: F811
    _save(repo, "job-expired", NOW - timedelta(days=400))
    assert sweep(table, NOW).deleted_expired == 2
    again = sweep(table, NOW)
    assert again.deleted == 0 and again.complete is True


# --- Owner 単位の削除（要件 21.6） ---------------------------------------------------------


def test_owner_deletion_includes_queued_and_processing_jobs(table, repo) -> None:  # noqa: F811
    created = NOW - timedelta(hours=2)
    _save(repo, "job-q", created, status=JobStatus.QUEUED)
    _save(repo, "job-p", created, status=JobStatus.PROCESSING)
    _save(repo, "job-keep", created, owner="owner-2")
    accepted = NOW - timedelta(hours=1)
    repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=accepted, as_of=accepted)
    result = sweep(table, NOW)
    assert result.deleted_owner == 4
    assert result.overdue == 0
    assert repo.get_job("job-keep", CLIENT) is not None
    remaining_owner_keys = [i for i in table.scan()["Items"] if f"#OWNER#{OWNER}" in i["PK"]]
    assert remaining_owner_keys == []


def test_owner_deletion_reports_overdue_after_24_hours(table, repo) -> None:  # noqa: F811
    _save(repo, "job-late", NOW - timedelta(days=3))
    _save(repo, "job-ontime", NOW - timedelta(days=3), owner="owner-2")
    repo.mark_owner_deleted(
        CLIENT, OWNER, deleted_at=NOW - timedelta(hours=25), as_of=NOW - timedelta(hours=25)
    )
    repo.mark_owner_deleted(
        CLIENT, "owner-2", deleted_at=NOW - timedelta(hours=23), as_of=NOW - timedelta(hours=23)
    )
    result = sweep(table, NOW)
    assert result.deleted_owner == 4
    assert result.overdue == 2  # 25 時間前に受け付けた Owner の Job と Candidate だけ


def test_owner_deletion_for_owner_without_data_deletes_nothing(table, repo) -> None:  # noqa: F811
    _save(repo, "job-1", NOW - timedelta(days=1))
    assert repo.mark_owner_deleted(CLIENT, "nobody", deleted_at=NOW, as_of=NOW) == 0
    result = sweep(table, NOW)
    assert result.deleted == 0
    assert repo.get_job("job-1", CLIENT) is not None


# --- 期限内に終わらないときの継続（要件 21.10） ----------------------------------------------


def _save_many_pages(repo: DynamoJobRepository, created: datetime) -> None:
    """scan が複数ページになる量のデータを保存する（1 ページは約 1 MB）。"""
    body = "あ" * 3000
    for n in range(3):
        _save(repo, f"job-{n}", created, candidates=150, body=body)


def test_stopped_sweep_makes_progress_and_next_run_finishes(table, repo) -> None:  # noqa: F811
    _save_many_pages(repo, NOW - timedelta(days=400))
    total = _data_item_count(table)
    assert total == 3 * 151

    first = sweep(table, NOW, should_stop=lambda: True)
    assert first.complete is False
    assert 0 < first.deleted < total  # 1 ページ分は進み、全部は終わっていない
    assert _data_item_count(table) == total - first.deleted

    second = sweep(table, NOW)
    assert second.complete is True
    assert first.deleted + second.deleted == total
    assert _data_item_count(table) == 0


def test_repeated_short_runs_eventually_delete_everything(table, repo) -> None:  # noqa: F811
    _save_many_pages(repo, NOW - timedelta(days=400))
    previous = _data_item_count(table)
    for _ in range(20):
        result = sweep(table, NOW, should_stop=lambda: True)
        remaining = _data_item_count(table)
        assert remaining < previous or remaining == 0  # 毎回前に進む
        previous = remaining
        if result.complete:
            break
    assert _data_item_count(table) == 0


def test_owner_deletion_continues_across_runs(table, repo) -> None:  # noqa: F811
    _save_many_pages(repo, NOW - timedelta(days=1))
    accepted = NOW - timedelta(hours=1)
    marked = repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=accepted, as_of=accepted)
    assert marked == 3 * 151
    first = sweep(table, NOW, should_stop=lambda: True)
    assert first.complete is False and first.deleted_owner > 0
    second = sweep(table, NOW)
    assert second.complete is True
    assert first.deleted_owner + second.deleted_owner == marked
    assert _data_item_count(table) == 0


def test_overdue_items_still_deleted_on_later_run_and_reported(table, repo, caplog) -> None:  # noqa: F811
    """期限（24 時間）を過ぎても残っていた項目は、削除を続けたうえで件数とエラーログに出す。"""
    DynamoApiClientStore(table).put_client(
        ApiClientConfig(client_id=CLIENT, retention_days=RETENTION_DAYS)
    )
    _save(repo, "job-late", NOW - timedelta(days=RETENTION_DAYS + 3))
    with caplog.at_level(logging.ERROR, logger="message_api.workers.deletion_worker"):
        out = lambda_handler_with(table, remaining_ms=None)
    assert out["deleted_expired"] == 2
    assert out["overdue"] == 2
    assert out["complete"] is True
    assert any("overdue=2" in r.getMessage() for r in caplog.records)


def test_lambda_handler_stops_when_remaining_time_is_short_and_resumes(table, repo) -> None:  # noqa: F811
    _save_many_pages(repo, NOW - timedelta(days=400))
    total = _data_item_count(table)
    short = lambda_handler_with(table, remaining_ms=DEFAULT_STOP_MARGIN_MS - 1)
    assert short["complete"] is False
    assert 0 < short["deleted_expired"] < total
    full = lambda_handler_with(table, remaining_ms=DEFAULT_STOP_MARGIN_MS * 10)
    assert full["complete"] is True
    assert short["deleted_expired"] + full["deleted_expired"] == total
    assert _data_item_count(table) == 0


# --- 補助 -------------------------------------------------------------------------------


class _Context:
    def __init__(self, remaining_ms: int) -> None:
        self._remaining_ms = remaining_ms

    def get_remaining_time_in_millis(self) -> int:
        return self._remaining_ms


class _Resource:
    def __init__(self, table: Any) -> None:
        self._table = table

    def Table(self, name: str) -> Any:  # noqa: N802
        return self._table


def lambda_handler_with(table: Any, *, remaining_ms: int | None) -> dict[str, Any]:
    """boto3 を差し替えて lambda_handler を呼ぶ。remaining_ms が None なら context なし。"""
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("TABLE_NAME", table.name)
        mp.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
        mp.setattr(boto3, "resource", lambda *a, **k: _Resource(table))
        context = None if remaining_ms is None else _Context(remaining_ms)
        return lambda_handler({}, context)
    finally:
        mp.undo()
