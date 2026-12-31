"""削除の結合テスト（要件 21.5、21.6、21.10）。moto の DynamoDB に対して実行する。

test_deletion_worker.py の補完として、次を確かめる。
- DynamoDB TTL を最終手段として併用する設定（TTL 属性名 ``ttl`` と、項目の値）
- 期限切れ・Project の削除の境界（24 時間の期限の報告）
- 期限内に終わらないときの継続（打ち切りと、次の起動での再開、期限超過の報告）
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest

from message_api.domain.api_client import ApiClientConfig
from message_api.infra import keys
from message_api.infra.api_client_store import DynamoApiClientStore
from message_api.infra.job_repository import DynamoJobRepository
from message_api.workers.deletion_worker import DEFAULT_STOP_MARGIN_MS, lambda_handler, sweep
from tests.integration.deletion_support import (
    NOW,
    all_items,
    data_item_count,
    populate_project,
    save_job,
)
from tests.integration.job_support import CLIENT, PROJECT_ID, SCOPE

RETENTION_DAYS = 30
DATA_STACK = Path(__file__).resolve().parents[2] / "cdk" / "stacks" / "data_stack.py"


def _save_many_pages(repo: DynamoJobRepository, created: datetime) -> None:
    """scan が複数ページになる量のデータを保存する（1 ページは約 1 MB）。"""
    body = "あ" * 3000
    for n in range(3):
        save_job(repo, f"job-{n}", created, candidates=150, body=body)


# --- DynamoDB TTL の併用（要件 21.5） ---------------------------------------------------


def test_cdk_enables_ttl_on_the_attribute_the_repository_writes() -> None:
    """CDK のテーブル定義の TTL 属性名が、リポジトリの書く属性名 ``ttl`` と一致する。"""
    assert 'time_to_live_attribute="ttl"' in DATA_STACK.read_text(encoding="utf-8")


def test_items_carry_ttl_equal_to_retention_expiry(table, repo) -> None:  # noqa: ANN001
    created = NOW - timedelta(days=1)
    save_job(repo, "job-1", created)
    expected = int((created + timedelta(days=RETENTION_DAYS)).timestamp())
    stored = [
        i
        for i in table.scan()["Items"]
        if keys.JOB_SK_MARKER in i["SK"] or keys.CANDIDATE_SK_MARKER in i["SK"]
    ]
    assert len(stored) == 2  # Job と Candidate
    assert {int(i["ttl"]) for i in stored} == {expected}


def test_project_info_and_documents_have_no_ttl(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    assert [i for i in all_items(table) if "ttl" in i] == []


def test_table_accepts_ttl_setting_and_sweep_still_deletes_first(table, repo) -> None:  # noqa: ANN001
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
    save_job(repo, "job-expired", NOW - timedelta(days=RETENTION_DAYS, hours=1))
    assert data_item_count(table) == 2
    sweep(table, NOW)
    assert data_item_count(table) == 0


def test_retention_change_is_applied_before_ttl(table, repo) -> None:  # noqa: ANN001
    """保持期間を短くしても、項目の TTL は書いた時点の値のまま。消すのは掃き取りの役目。"""
    save_job(repo, "job-1", NOW - timedelta(days=10), ttl_days=RETENTION_DAYS)
    DynamoApiClientStore(table).put_client(ApiClientConfig(client_id=CLIENT, retention_days=5))
    sweep(table, NOW)
    assert data_item_count(table) == 0


# --- 期限切れ（要件 21.5） ---------------------------------------------------------------


def test_expired_job_and_all_its_candidates_are_deleted(table, repo) -> None:  # noqa: ANN001
    DynamoApiClientStore(table).put_client(
        ApiClientConfig(client_id=CLIENT, retention_days=RETENTION_DAYS)
    )
    save_job(repo, "job-expired", NOW - timedelta(days=RETENTION_DAYS, minutes=1), candidates=3)
    save_job(
        repo,
        "job-live",
        NOW - timedelta(days=RETENTION_DAYS) + timedelta(minutes=1),
        candidates=3,
    )
    result = sweep(table, NOW)
    assert result.deleted_expired == 4  # Job 1 + Candidate 3
    assert result.overdue == 0
    assert repo.get_job(SCOPE, PROJECT_ID, "job-expired") is None
    assert all(repo.get_candidate(SCOPE, PROJECT_ID, f"job-expired-c{i}") is None for i in range(3))
    assert repo.get_job(SCOPE, PROJECT_ID, "job-live") is not None


# --- 期限内に終わらないときの継続（要件 21.10） ----------------------------------------------


def test_stopped_sweep_makes_progress_and_next_run_finishes(table, repo) -> None:  # noqa: ANN001
    _save_many_pages(repo, NOW - timedelta(days=400))
    total = data_item_count(table)
    assert total == 3 * 151
    first = sweep(table, NOW, should_stop=lambda: True)
    assert first.complete is False
    assert 0 < first.deleted < total  # 1 ページ分は進み、全部は終わっていない
    assert data_item_count(table) == total - first.deleted
    second = sweep(table, NOW)
    assert second.complete is True
    assert first.deleted + second.deleted == total
    assert data_item_count(table) == 0


def test_repeated_short_runs_eventually_delete_everything(table, repo) -> None:  # noqa: ANN001
    _save_many_pages(repo, NOW - timedelta(days=400))
    previous = data_item_count(table)
    for _ in range(20):
        result = sweep(table, NOW, should_stop=lambda: True)
        remaining = data_item_count(table)
        assert remaining < previous or remaining == 0  # 毎回前に進む
        previous = remaining
        if result.complete:
            break
    assert data_item_count(table) == 0


def test_project_deletion_continues_across_runs(table, repo, projects) -> None:  # noqa: ANN001
    for number in range(3):
        populate_project(projects, f"prj_{number}", event_id=None)
        save_job(repo, f"job-{number}", NOW - timedelta(days=1), project_id=f"prj_{number}")
    assert projects.mark_owner_deleted(SCOPE, NOW - timedelta(hours=1)) == 3
    calls = iter(range(100))
    # 1 回目の確認（Job と Candidate のページの後）は続け、Project を 1 つ消した後で打ち切る
    first = sweep(table, NOW, should_stop=lambda: next(calls) >= 1)
    assert first.complete is False and first.deleted_owner > 0
    second = sweep(table, NOW)
    assert second.complete is True
    assert not [i for i in all_items(table) if "#OWNER#" in i["PK"]]
    # 1 つの Project あたり、根、Info、Document、Job、Candidate の 5 項目（Tag の索引は数えない）
    assert first.deleted_owner + second.deleted_owner == 3 * 5


def test_root_is_removed_last_so_an_interrupted_purge_is_resumed(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=1))
    roots = [i for i in all_items(table) if i["SK"] == "PROJECT#prj_a"]
    assert len(roots) == 1  # 掃き取りの前は、根が残っていて、次の起動で見つけられる
    sweep(table, NOW)
    assert [i for i in all_items(table) if i["SK"] == "PROJECT#prj_a"] == []


def test_overdue_items_still_deleted_on_later_run_and_reported(  # noqa: ANN201
    table,
    repo,
    caplog,
) -> None:
    """期限（24 時間）を過ぎても残っていた項目は、削除を続けたうえで件数とエラーログに出す。"""
    DynamoApiClientStore(table).put_client(
        ApiClientConfig(client_id=CLIENT, retention_days=RETENTION_DAYS)
    )
    save_job(repo, "job-late", NOW - timedelta(days=RETENTION_DAYS + 3))
    with caplog.at_level(logging.ERROR, logger="message_api.workers.deletion_worker"):
        out = lambda_handler_with(table, remaining_ms=None)
    assert out["deleted_expired"] == 2
    assert out["overdue"] == 2
    assert out["complete"] is True
    assert any("overdue=2" in r.getMessage() for r in caplog.records)


def test_lambda_handler_stops_when_remaining_time_is_short_and_resumes(table, repo) -> None:  # noqa: ANN001
    _save_many_pages(repo, NOW - timedelta(days=400))
    total = data_item_count(table)
    short = lambda_handler_with(table, remaining_ms=DEFAULT_STOP_MARGIN_MS - 1)
    assert short["complete"] is False
    assert 0 < short["deleted_expired"] < total
    full = lambda_handler_with(table, remaining_ms=DEFAULT_STOP_MARGIN_MS * 10)
    assert full["complete"] is True
    assert short["deleted_expired"] + full["deleted_expired"] == total
    assert data_item_count(table) == 0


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
