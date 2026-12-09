"""削除ワーカーのテスト（要件 21.3〜21.6、21.8、21.10）。moto の DynamoDB に対して実行する。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from message_api.domain.api_client import ApiClientConfig
from message_api.infra.api_client_store import DynamoApiClientStore
from message_api.infra.job_repository import DynamoJobRepository
from message_api.workers.deletion_worker import lambda_handler, sweep
from tests.integration.test_job_repository import CLIENT, OWNER, make_candidate, make_job

NOW = datetime(2025, 6, 1, 0, 0, 0, tzinfo=UTC)
OTHER_CLIENT = "client-b"


def _save(
    repo: DynamoJobRepository,
    job_id: str,
    age_days: float,
    *,
    client: str = CLIENT,
    owner: str = OWNER,
) -> None:
    created = NOW - timedelta(days=age_days)
    repo.put_job(client, owner, make_job(job_id, created), ttl_days=3650)
    repo.put_candidates(
        client,
        owner,
        job_id,
        [make_candidate(f"{job_id}-c")],
        event_ref=None,
        platform="x",
        created_at=created,
        ttl_days=3650,
    )


def _remaining_jobs(repo: DynamoJobRepository, *job_ids: str, client: str = CLIENT) -> set[str]:
    return {j for j in job_ids if repo.get_job(j, client) is not None}


def _set_retention(table: Any, client: str, days: int) -> None:
    DynamoApiClientStore(table).put_client(ApiClientConfig(client_id=client, retention_days=days))


def test_default_retention_is_365_days(table, repo) -> None:  # noqa: F811
    _save(repo, "job-old", 366)
    _save(repo, "job-new", 364)
    result = sweep(table, NOW)
    assert result.deleted_expired == 2  # Job と Candidate
    assert _remaining_jobs(repo, "job-old", "job-new") == {"job-new"}
    assert repo.get_candidate("job-old-c", CLIENT) is None
    assert repo.get_candidate("job-new-c", CLIENT) is not None


def test_retention_is_per_client_and_uses_current_setting(table, repo) -> None:  # noqa: F811
    _set_retention(table, CLIENT, 30)
    _set_retention(table, OTHER_CLIENT, 100)
    _save(repo, "job-a", 40)
    _save(repo, "job-b", 40, client=OTHER_CLIENT)
    sweep(table, NOW)
    assert repo.get_job("job-a", CLIENT) is None
    assert repo.get_job("job-b", OTHER_CLIENT) is not None
    # 保持期間を短くすると、次の掃き取りで新しい期間に従う
    _set_retention(table, OTHER_CLIENT, 10)
    sweep(table, NOW)
    assert repo.get_job("job-b", OTHER_CLIENT) is None


def test_item_exactly_at_expiry_is_deleted(table, repo) -> None:  # noqa: F811
    _set_retention(table, CLIENT, 30)
    _save(repo, "job-edge", 30)
    sweep(table, NOW)
    assert repo.get_job("job-edge", CLIENT) is None


def test_owner_marked_items_are_physically_deleted(table, repo) -> None:  # noqa: F811
    _save(repo, "job-1", 1)
    _save(repo, "job-2", 1, owner="owner-2")
    repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=NOW - timedelta(hours=1), as_of=NOW)
    result = sweep(table, NOW)
    assert result.deleted_owner == 2
    keys_left = {(i["PK"], i["SK"]) for i in table.scan()["Items"]}
    assert not any("owner-1" in pk for pk, _ in keys_left)
    assert repo.get_job("job-2", CLIENT) is not None  # 他 Owner は残る


def test_items_created_after_acceptance_are_kept(table, repo) -> None:  # noqa: F811
    _save(repo, "job-before", 2)
    accepted = NOW - timedelta(days=1)
    repo.mark_owner_deleted(CLIENT, OWNER, deleted_at=accepted, as_of=accepted)
    _save(repo, "job-after", 0.5)
    sweep(table, NOW)
    assert repo.get_job("job-after", CLIENT) is not None


def test_non_data_items_are_untouched(table, repo) -> None:  # noqa: F811
    _set_retention(table, CLIENT, 1)
    DynamoApiClientStore(table).add_token(CLIENT, "hash")
    _save(repo, "job-old", 100)
    sweep(table, NOW)
    store = DynamoApiClientStore(table)
    client = store.get_client(CLIENT)
    assert client is not None and client.token_hashes == ("hash",)


def test_overdue_items_are_counted(table, repo) -> None:  # noqa: F811
    _set_retention(table, CLIENT, 10)
    _save(repo, "job-late", 12)  # 期限の 2 日後
    _save(repo, "job-ontime", 10.5)  # 期限の 12 時間後
    result = sweep(table, NOW)
    assert result.deleted_expired == 4
    assert result.overdue == 2


def test_stops_when_asked_and_resumes_next_run(table, repo) -> None:  # noqa: F811
    for i in range(3):
        _save(repo, f"job-{i}", 400)
    first = sweep(table, NOW, should_stop=lambda: True)
    assert first.complete is False
    second = sweep(table, NOW)
    assert second.complete is True
    assert _remaining_jobs(repo, "job-0", "job-1", "job-2") == set()


def test_lambda_handler(table, repo, monkeypatch) -> None:  # noqa: F811
    import boto3

    _save(repo, "job-old", 400)
    monkeypatch.setenv("TABLE_NAME", table.name)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")
    monkeypatch.setattr(boto3, "resource", lambda *a, **k: _FakeResource(table))
    out = lambda_handler({}, None)
    assert out["deleted_expired"] == 2 and out["complete"] is True


class _FakeResource:
    def __init__(self, table: Any) -> None:
        self._table = table

    def Table(self, name: str) -> Any:  # noqa: N802
        return self._table
