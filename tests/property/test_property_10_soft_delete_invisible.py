"""Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
**Validates: Requirements 7.1, 13.8, 21.7**

Project の論理削除（``delete_project``）と Owner 単位の削除（``mark_owner_deleted``）の後は、
その Project の Generation_Job と Candidate が、Job_ID による取得、履歴の検索、Candidate の取得、
Job の Candidate 一覧のどれにも現れない（配下は Project の根の確認を経由して届くため）。
受付より後に作った Project、他の Owner、他の API_Client のデータは見えたままである。
Event の削除では、Event を指定して作った履歴は残る。Content_Policy 違反で除いた Candidate
（``mark_candidates_hidden``）は、取得・検索・一覧のどれにも現れない。

方式: moto のテーブルをモジュール単位で 1 つ作り、各例では例ごとに一意な client_id・owner_id を
使うので、例どうしは干渉しない。moto への書き込みが多いため、このファイルに限り
``max_examples=15`` を個別に指定する（共通プロファイルの 200 例では遅い）。
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.app.candidate_query import get_candidate, search_candidates
from message_api.app.job_query import get_generation_job
from message_api.domain.enums import JobStatus
from message_api.domain.errors import ApiError
from message_api.domain.models import Event, Project, Scope
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.job_support import make_candidate, make_job, put_candidates

TABLE_NAME = "message-api-property-10"
BASE = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
# 削除の受付時点。これまでに作成した Project が削除の対象になる
ACCEPTED_AT = BASE + timedelta(days=1)
AFTER = BASE + timedelta(days=2)
_counter = itertools.count()
PBT = settings(max_examples=15, deadline=None)


@pytest.fixture(scope="module")
def table() -> Iterator[Any]:
    """cdk の data_stack と同じキーと GSI を持つテーブルをモジュール単位で作る。"""
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        resource.create_table(
            TableName=TABLE_NAME,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": name, "AttributeType": "S"}
                for name in ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index,
                    "KeySchema": [
                        {"AttributeName": f"{index}PK", "KeyType": "HASH"},
                        {"AttributeName": f"{index}SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for index in ("GSI1", "GSI2")
            ],
        )
        yield resource.Table(TABLE_NAME)


@dataclass(frozen=True)
class Stored:
    """保存したデータの識別子（Project、Job、Candidate）。"""

    project_id: str
    job_id: str
    candidate_ids: tuple[str, ...]
    event_id: str | None


@dataclass
class Repos:
    jobs: DynamoJobRepository
    projects: DynamoProjectRepository


def _repos(table: Any) -> Repos:
    return Repos(
        DynamoJobRepository(table, cursor_secret=b"s"),
        DynamoProjectRepository(table, cursor_secret=b"s"),
    )


def _new_scope() -> Scope:
    serial = next(_counter)
    return Scope(f"client-{serial}", f"owner-{serial}")


def _save(
    repos: Repos,
    scope: Scope,
    count: int,
    created_at: datetime,
    *,
    with_event: bool = False,
    status: JobStatus = JobStatus.SUCCEEDED,
) -> Stored:
    """Project 1 件と、その Job 1 件、Candidate n 件を保存する。ID は呼び出しごとに一意。"""
    serial = next(_counter)
    project_id = f"prj_{serial}"
    event_id = f"evt_{serial}" if with_event else None
    repos.projects.create_project(
        scope, Project(project_id, "企画", (), 1, created_at, created_at), []
    )
    if event_id is not None:
        repos.projects.create_event(
            scope,
            Event(event_id, project_id, "前夜祭", None, None, (), 1, created_at, created_at),
            [],
        )
    job_id = f"job-{serial}"
    repos.jobs.put_job(
        scope, make_job(job_id, created_at, project_id, scope, status, event_id), ttl_days=30
    )
    ids = tuple(f"cand-{serial}-{n}" for n in range(count))
    put_candidates(
        repos.jobs,
        [make_candidate(cid) for cid in ids],
        job_id=job_id,
        project_id=project_id,
        event_id=event_id,
        created_at=created_at,
        scope=scope,
    )
    return Stored(project_id, job_id, ids, event_id)


def _history(repos: Repos, scope: Scope, project_id: str) -> set[str] | None:
    """履歴の検索（アプリの入口）。Project が見えなければ None。"""
    try:
        response = search_candidates(repos.jobs, repos.projects, scope, project_id, {})
    except ApiError as error:
        assert error.http_status == 404
        return None
    return {item["candidate_id"] for item in response.body["items"]}  # type: ignore[attr-defined]


def _assert_hidden(repos: Repos, scope: Scope, stored: Stored) -> None:
    """Project の配下が、アプリの入口のどれからも見えない。"""
    pid = stored.project_id
    assert repos.projects.get_project(scope, pid) is None
    with pytest.raises(ApiError) as info:
        get_generation_job(repos.jobs, repos.projects, scope, pid, stored.job_id)
    assert info.value.http_status == 404
    assert _history(repos, scope, pid) is None
    for candidate_id in stored.candidate_ids:
        with pytest.raises(ApiError) as cand:
            get_candidate(repos.jobs, repos.projects, scope, pid, candidate_id)
        assert cand.value.http_status == 404


def _assert_visible(repos: Repos, scope: Scope, stored: Stored) -> None:
    pid = stored.project_id
    assert repos.projects.get_project(scope, pid) is not None
    response = get_generation_job(repos.jobs, repos.projects, scope, pid, stored.job_id)
    assert response.status == 200
    assert _history(repos, scope, pid) == set(stored.candidate_ids)
    for candidate_id in stored.candidate_ids:
        assert get_candidate(repos.jobs, repos.projects, scope, pid, candidate_id).status == 200


counts = st.lists(st.integers(min_value=1, max_value=3), min_size=1, max_size=3)


@PBT
@given(before=counts, after=counts)
def test_owner_deletion_hides_accepted_projects_only(
    table: Any, before: list[int], after: list[int]
) -> None:
    """Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
    **Validates: Requirements 13.8, 21.7**
    受付までに作成した Project の配下は見えなくなり、受付より後の Project、他の Owner、
    他の API_Client のデータは見えたまま。同じ Owner の再削除は 0 件で、結果は変わらない。
    """
    repos = _repos(table)
    scope = _new_scope()
    other_owner = Scope(scope.client_id, f"{scope.owner_id}-other")
    other_client = Scope(f"{scope.client_id}-other", scope.owner_id)
    deleted = [_save(repos, scope, n, BASE + timedelta(minutes=i)) for i, n in enumerate(before)]
    others = [_save(repos, other_owner, n, BASE) for n in before]
    foreign = [_save(repos, other_client, n, BASE) for n in before]
    for stored in deleted:
        _assert_visible(repos, scope, stored)
    assert repos.projects.mark_owner_deleted(scope, ACCEPTED_AT) == len(deleted)
    # 受付より後に作成した Project は、削除の対象にならない
    later = [_save(repos, scope, n, AFTER + timedelta(minutes=i)) for i, n in enumerate(after)]
    for stored in deleted:
        _assert_hidden(repos, scope, stored)
    for stored in later:
        _assert_visible(repos, scope, stored)
    for stored in others:
        _assert_visible(repos, other_owner, stored)
    for stored in foreign:
        _assert_visible(repos, other_client, stored)
    # 削除は冪等: 同じ受付時点でもう一度削除しても、件数は 0 で結果は変わらない
    assert repos.projects.mark_owner_deleted(scope, ACCEPTED_AT) == 0
    for stored in deleted:
        _assert_hidden(repos, scope, stored)
    for stored in later:
        _assert_visible(repos, scope, stored)
    assert repos.projects.list_projects(scope, [], 100, None).items[0].project_id in {
        s.project_id for s in later
    }


@PBT
@given(counts=counts, data=st.data())
def test_project_deletion_hides_only_that_project(
    table: Any, counts: list[int], data: st.DataObject
) -> None:
    """Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
    **Validates: Requirements 7.1, 21.7**
    1 つの Project を削除すると、その Job と Candidate が見えなくなり、同じ Owner の
    別の Project は見えたまま。
    """
    repos = _repos(table)
    scope = _new_scope()
    stored = [_save(repos, scope, n, BASE + timedelta(minutes=i)) for i, n in enumerate(counts)]
    target = data.draw(st.sampled_from(stored))
    assert repos.projects.delete_project(scope, target.project_id, ACCEPTED_AT)
    for item in stored:
        if item is target:
            _assert_hidden(repos, scope, item)
        else:
            _assert_visible(repos, scope, item)
    assert not repos.projects.delete_project(scope, target.project_id, ACCEPTED_AT)


@PBT
@given(count=st.integers(min_value=1, max_value=3))
def test_event_deletion_keeps_history(table: Any, count: int) -> None:
    """Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
    **Validates: Requirements 7.3**
    Event を削除しても、その Event を指定して作った Job と Candidate は、Project の履歴として
    取得・検索できる（``event_id`` で絞り込める）。
    """
    repos = _repos(table)
    scope = _new_scope()
    stored = _save(repos, scope, count, BASE, with_event=True)
    assert stored.event_id is not None
    assert repos.projects.delete_event(scope, stored.project_id, stored.event_id, ACCEPTED_AT)
    assert repos.projects.get_event(scope, stored.project_id, stored.event_id) is None
    _assert_visible(repos, scope, stored)
    page = repos.jobs.search_candidates(scope, stored.project_id, event_id=stored.event_id)
    assert {r.candidate_id for r in page.items} == set(stored.candidate_ids)


@PBT
@given(specs=counts, data=st.data())
def test_hidden_candidates_are_invisible(table: Any, specs: list[int], data: st.DataObject) -> None:
    """Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
    **Validates: Requirements 13.8**
    Content_Policy 違反で除いた Candidate（mark_candidates_hidden）は、取得・検索・
    Job の Candidate 一覧のどれにも現れない。除いていない Candidate と Job は見えたまま。
    """
    repos = _repos(table)
    scope = _new_scope()
    stored = _save(repos, scope, sum(specs) + 1, BASE)
    pid = stored.project_id
    hidden = data.draw(st.lists(st.sampled_from(stored.candidate_ids), min_size=1, unique=True))
    assert repos.projects.mark_candidates_hidden(scope, pid, hidden, hidden_at=ACCEPTED_AT) == len(
        hidden
    )
    # 再実行と、別の Owner・Project の指定は何も起きない
    assert repos.projects.mark_candidates_hidden(scope, pid, hidden, hidden_at=ACCEPTED_AT) == 0
    other = Scope(scope.client_id, f"{scope.owner_id}-x")
    assert (
        repos.projects.mark_candidates_hidden(
            other, pid, list(stored.candidate_ids), hidden_at=BASE
        )
        == 0
    )
    assert (
        repos.projects.mark_candidates_hidden(
            scope, "prj_other", list(stored.candidate_ids), hidden_at=BASE
        )
        == 0
    )
    searched = _history(repos, scope, pid)
    assert searched == set(stored.candidate_ids) - set(hidden)
    for cid in stored.candidate_ids:
        found = repos.jobs.get_candidate(scope, pid, cid)
        assert (found is None) is (cid in hidden)
    listed = {
        s.candidate.candidate_id for s in repos.jobs.list_job_candidates(scope, pid, stored.job_id)
    }
    assert listed == set(stored.candidate_ids) - set(hidden)
    assert repos.jobs.get_job(scope, pid, stored.job_id) is not None


def test_deleting_owner_without_data_is_noop(table: Any) -> None:
    """Property 10: 論理削除後の Project の配下は、どの操作からも見えない。
    **Validates: Requirements 21.9**
    対象のデータがない Owner の削除は例外にならず、0 件を返す。
    """
    assert _repos(table).projects.mark_owner_deleted(_new_scope(), ACCEPTED_AT) == 0
