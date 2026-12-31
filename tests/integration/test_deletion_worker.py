"""削除ワーカーのテスト（要件 21.3〜21.6、21.8、21.10）。moto の DynamoDB に対して実行する。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from message_api.domain.api_client import ApiClientConfig
from message_api.domain.models import Document, Scope
from message_api.infra.api_client_store import DynamoApiClientStore
from message_api.infra.job_repository import DynamoJobRepository
from message_api.workers.deletion_worker import lambda_handler, sweep
from tests.integration.deletion_support import (
    NOW,
    all_items,
    data_item_count,
    populate_project,
    projects_target,
    save_job,
)
from tests.integration.job_support import CLIENT, OWNER, PROJECT_ID, SCOPE, make_project

OTHER_CLIENT = "client-b"


def _remaining_jobs(repo: DynamoJobRepository, *job_ids: str, scope: Scope = SCOPE) -> set[str]:
    return {j for j in job_ids if repo.get_job(scope, PROJECT_ID, j) is not None}


def _set_retention(table: Any, client: str, days: int) -> None:
    DynamoApiClientStore(table).put_client(ApiClientConfig(client_id=client, retention_days=days))


def test_default_retention_is_365_days(table, repo) -> None:  # noqa: ANN001
    save_job(repo, "job-old", NOW - timedelta(days=366))
    save_job(repo, "job-new", NOW - timedelta(days=364))
    result = sweep(table, NOW)
    assert result.deleted_expired == 2  # Job と Candidate
    assert _remaining_jobs(repo, "job-old", "job-new") == {"job-new"}
    assert repo.get_candidate(SCOPE, PROJECT_ID, "job-old-c0") is None
    assert repo.get_candidate(SCOPE, PROJECT_ID, "job-new-c0") is not None


def test_retention_is_per_client_and_uses_current_setting(table, repo) -> None:  # noqa: ANN001
    other = Scope(OTHER_CLIENT, OWNER)
    _set_retention(table, CLIENT, 30)
    _set_retention(table, OTHER_CLIENT, 100)
    save_job(repo, "job-a", NOW - timedelta(days=40))
    save_job(repo, "job-b", NOW - timedelta(days=40), scope=other)
    sweep(table, NOW)
    assert repo.get_job(SCOPE, PROJECT_ID, "job-a") is None
    assert repo.get_job(other, PROJECT_ID, "job-b") is not None
    # 保持期間を短くすると、次の掃き取りで新しい期間に従う
    _set_retention(table, OTHER_CLIENT, 10)
    sweep(table, NOW)
    assert repo.get_job(other, PROJECT_ID, "job-b") is None


def test_item_exactly_at_expiry_is_deleted(table, repo) -> None:  # noqa: ANN001
    _set_retention(table, CLIENT, 30)
    save_job(repo, "job-edge", NOW - timedelta(days=30))
    sweep(table, NOW)
    assert repo.get_job(SCOPE, PROJECT_ID, "job-edge") is None


def test_hidden_candidates_are_physically_deleted(table, repo, projects) -> None:  # noqa: ANN001
    make_project(projects)
    save_job(repo, "job-1", NOW - timedelta(days=1), candidates=2)
    projects.mark_candidates_hidden(
        SCOPE, PROJECT_ID, ["job-1-c0"], hidden_at=NOW - timedelta(hours=1)
    )
    result = sweep(table, NOW)
    assert result.deleted_owner == 1
    assert repo.get_candidate(SCOPE, PROJECT_ID, "job-1-c1") is not None


def test_deleted_project_is_removed_with_everything_under_it(table, repo, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    populate_project(projects, "prj_b", event_id="evt_2")
    save_job(repo, "job-a", NOW - timedelta(days=1), project_id="prj_a", event_id="evt_1")
    save_job(repo, "job-b", NOW - timedelta(days=1), project_id="prj_b")
    assert projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=1))
    result = sweep(table, NOW)
    assert result.complete is True and result.deleted_owner > 0
    leftovers = [i["SK"] for i in all_items(table) if "prj_a" in i["SK"]]
    assert leftovers == []  # 根、Event、Info、Document、Job、Candidate、Tag の索引のすべて
    assert repo.get_job(SCOPE, "prj_a", "job-a") is None
    # 別の Project は残る
    assert projects.get_project(SCOPE, "prj_b") is not None
    assert projects.get_event(SCOPE, "prj_b", "evt_2") is not None
    assert repo.get_job(SCOPE, "prj_b", "job-b") is not None


class _RecordingTable:
    """``query`` の引数を記録するテーブル。処理は moto のテーブルに任せる。

    moto は結果整合の読み取りでも最新の値を返すので、取りこぼしは再現できない。配下を集める
    Query に ``ConsistentRead=True`` が渡ることを確かめる。
    """

    def __init__(self, real: Any) -> None:
        self._real = real
        self.queries: list[dict[str, Any]] = []

    def query(self, **kwargs: Any) -> Any:
        self.queries.append(dict(kwargs))
        return self._real.query(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def test_purge_collects_children_with_strongly_consistent_queries(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    populate_project(projects, "prj_b", event_id="evt_2")
    assert projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=1))
    assert projects.delete_event(SCOPE, "prj_b", "evt_2", NOW - timedelta(hours=1))
    recording = _RecordingTable(table)
    sweep(recording, NOW)
    assert len(recording.queries) >= 2  # Project の配下と、Event の配下
    assert all(q.get("ConsistentRead") is True for q in recording.queries)
    assert [i["SK"] for i in all_items(table) if "prj_a" in i["SK"] or "evt_2" in i["SK"]] == []


def test_project_purge_removes_tag_indexes_of_project_and_events(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a", tags=("夏", "祭"), event_tags=("前夜祭",))
    projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=1))
    sweep(table, NOW)
    assert [i for i in all_items(table) if i["SK"].startswith(("TAGP#", "TAGE#"))] == []


def test_deleted_event_removes_its_info_documents_and_tags_but_keeps_history(  # noqa: ANN201
    table, repo, projects
) -> None:
    populate_project(projects, "prj_a")
    projects.create_document(
        SCOPE,
        projects_target("prj_a", "evt_1"),
        Document("doc_e", "概要", "本文", NOW, NOW),
    )
    save_job(repo, "job-e", NOW - timedelta(days=1), project_id="prj_a", event_id="evt_1")
    assert projects.delete_event(SCOPE, "prj_a", "evt_1", NOW - timedelta(hours=1))
    sweep(table, NOW)
    sks = [i["SK"] for i in all_items(table)]
    assert not [sk for sk in sks if "#EV#" in sk or "#EVD#" in sk or sk.startswith("TAGE#")]
    # Project と Project 自体の Info・Document、Event を指定して作った履歴は残る
    assert projects.get_project(SCOPE, "prj_a") is not None
    assert [i.key for i in projects.list_info(SCOPE, projects_target("prj_a")) or []] == ["会場"]
    assert repo.get_job(SCOPE, "prj_a", "job-e") is not None
    assert repo.get_candidate(SCOPE, "prj_a", "job-e-c0") is not None
    assert any(sk.startswith("TAGP#") for sk in sks)


def test_owner_deletion_marks_projects_and_sweep_removes_only_that_owner(  # noqa: ANN201
    table, repo, projects
) -> None:
    other = Scope(CLIENT, "owner-2")
    populate_project(projects, "prj_a")
    populate_project(projects, "prj_o", scope=other)
    save_job(repo, "job-a", NOW - timedelta(days=1), project_id="prj_a")
    save_job(repo, "job-o", NOW - timedelta(days=1), project_id="prj_o", scope=other)
    assert projects.mark_owner_deleted(SCOPE, NOW - timedelta(hours=1)) == 1
    sweep(table, NOW)
    assert not [i for i in all_items(table) if f"#OWNER#{OWNER}" in i["PK"]]
    assert projects.get_project(other, "prj_o") is not None
    assert repo.get_job(other, "prj_o", "job-o") is not None


def test_info_key_containing_job_marker_is_not_treated_as_a_job(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    at = NOW - timedelta(days=1000)
    projects.put_info(
        SCOPE, projects_target("prj_a"), "x#JOB#2000-01-01T00:00:00.000000Z#y", "v", at
    )
    sweep(table, NOW)
    keys = [i.key for i in projects.list_info(SCOPE, projects_target("prj_a")) or []]
    assert "x#JOB#2000-01-01T00:00:00.000000Z#y" in keys


def test_non_data_items_are_untouched(table, repo) -> None:  # noqa: ANN001
    _set_retention(table, CLIENT, 1)
    DynamoApiClientStore(table).add_token(CLIENT, "hash")
    save_job(repo, "job-old", NOW - timedelta(days=100))
    sweep(table, NOW)
    client = DynamoApiClientStore(table).get_client(CLIENT)
    assert client is not None and client.token_hashes == ("hash",)


def test_overdue_items_are_counted(table, repo) -> None:  # noqa: ANN001
    _set_retention(table, CLIENT, 10)
    save_job(repo, "job-late", NOW - timedelta(days=12))  # 期限の 2 日後
    save_job(repo, "job-ontime", NOW - timedelta(days=10, hours=12))  # 期限の 12 時間後
    result = sweep(table, NOW)
    assert result.deleted_expired == 4
    assert result.overdue == 2


def test_project_deleted_over_24_hours_ago_is_reported_overdue(table, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    populate_project(projects, "prj_b")
    projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=25))
    projects.delete_project(SCOPE, "prj_b", NOW - timedelta(hours=23))
    result = sweep(table, NOW)
    assert result.overdue == 1


def test_sweep_is_idempotent(table, repo, projects) -> None:  # noqa: ANN001
    populate_project(projects, "prj_a")
    save_job(repo, "job-a", NOW - timedelta(days=400), project_id="prj_a")
    projects.delete_project(SCOPE, "prj_a", NOW - timedelta(hours=1))
    first = sweep(table, NOW)
    assert first.deleted > 0
    again = sweep(table, NOW)
    assert again.deleted == 0 and again.complete is True
    assert data_item_count(table) == 0


def test_stops_when_asked_and_resumes_next_run(table, repo) -> None:  # noqa: ANN001
    for i in range(3):
        save_job(repo, f"job-{i}", NOW - timedelta(days=400))
    first = sweep(table, NOW, should_stop=lambda: True)
    assert first.complete is False
    second = sweep(table, NOW)
    assert second.complete is True
    assert _remaining_jobs(repo, "job-0", "job-1", "job-2") == set()


def test_lambda_handler(table, repo, monkeypatch) -> None:  # noqa: ANN001
    import boto3

    save_job(repo, "job-old", NOW - timedelta(days=400))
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
