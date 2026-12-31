"""Property 9: Owner・API_Client による区分は保たれる
**Validates: Requirements 1.5, 1.6, 1.11, 8.1, 8.12, 11.2, 21.1**

複数の (API_Client, Owner_ID) の組に、Project、Event、Info、Document、Tag、Generation_Job、
Candidate を保存した後、ある組での取得・一覧・Tag 検索・履歴の検索・論理削除が、その組に属する
データだけを対象にすることを確かめる。Owner_ID が同じで API_Client が異なる組を必ず含める。

方式: moto のテーブルはモジュール単位の fixture で 1 つだけ作る。各例では例ごとに一意な
接頭辞を client_id と各 ID に付け、例どうしが干渉しないようにする。
例の数はこのファイルに限り ``max_examples=25`` にする（保存と取得の往復が重いため）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.domain.models import (
    Document,
    Event,
    InfoItem,
    Project,
    Scope,
    Target,
)
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.job_support import make_candidate, make_job, put_candidates

TABLE_NAME = "message-api-property-09"
BASE_TIME = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
TTL_DAYS = 30
SECRET = b"property-09-secret"
_PROPERTY_SETTINGS = settings(max_examples=25, deadline=None)


@dataclass
class Repos:
    jobs: DynamoJobRepository
    projects: DynamoProjectRepository


@pytest.fixture(scope="module")
def repos() -> Iterator[Repos]:
    """モジュール内で共有する moto のテーブルとリポジトリを作る。"""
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
        table: Any = resource.Table(TABLE_NAME)
        yield Repos(
            DynamoJobRepository(table, cursor_secret=SECRET),
            DynamoProjectRepository(table, cursor_secret=SECRET),
        )


class Pair:
    """1 組の (API_Client, Owner_ID) と、保存したデータの識別子。"""

    def __init__(self, client_id: str, owner_id: str, index: int, count: int, minutes: int) -> None:
        self.scope = Scope(client_id, owner_id)
        tag = f"{client_id}-{owner_id}-{index}"
        self.project_id = f"prj_{tag}"
        self.event_id = f"evt_{tag}"
        self.document_id = f"doc_{tag}"
        self.job_id = f"job-{tag}"
        self.tag = "共通のタグ"
        self.candidate_ids = [f"cand-{tag}-{i}" for i in range(count)]
        self.created_at = BASE_TIME + timedelta(minutes=minutes)

    @property
    def key(self) -> tuple[str, str]:
        return (self.scope.client_id, self.scope.owner_id)


def _save(repos: Repos, pair: Pair) -> None:
    at = pair.created_at
    repos.projects.create_project(
        pair.scope,
        Project(pair.project_id, "企画", (pair.tag,), 1, at, at),
        [InfoItem("会場", "公園", at, at)],
    )
    repos.projects.create_event(
        pair.scope,
        Event(pair.event_id, pair.project_id, "前夜祭", None, None, (pair.tag,), 1, at, at),
        [],
    )
    repos.projects.create_document(
        pair.scope,
        Target(pair.project_id),
        Document(pair.document_id, "説明", "本文", at, at),
    )
    repos.jobs.put_job(
        pair.scope,
        make_job(pair.job_id, at, pair.project_id, pair.scope),
        ttl_days=TTL_DAYS,
    )
    put_candidates(
        repos.jobs,
        [make_candidate(cid) for cid in pair.candidate_ids],
        job_id=pair.job_id,
        project_id=pair.project_id,
        created_at=at,
        scope=pair.scope,
    )


@st.composite
def saved_pairs(draw: st.DrawFn) -> list[Pair]:
    """例ごとに一意な接頭辞を持つ、複数の (API_Client, Owner_ID) の組を作る。

    Owner_ID が同じで API_Client が異なる組（A/o1 と B/o1）を必ず含める。
    """
    prefix = uuid.uuid4().hex[:12]
    clients = [f"{prefix}-a", f"{prefix}-b", f"{prefix}-c"]
    owners = ["o1", "o2"]
    required = [(clients[0], "o1"), (clients[1], "o1")]
    optional = [(c, o) for c in clients for o in owners if (c, o) not in required]
    extra = draw(st.lists(st.sampled_from(optional), unique=True, max_size=len(optional)))
    pairs: list[Pair] = []
    for index, (client_id, owner_id) in enumerate([*required, *extra]):
        count = draw(st.integers(min_value=1, max_value=3))
        minutes = draw(st.integers(min_value=0, max_value=10_000))
        pairs.append(Pair(client_id, owner_id, index, count, minutes))
    return pairs


def _history_ids(repos: Repos, scope: Scope, project_id: str) -> list[str]:
    page = repos.jobs.search_candidates(scope, project_id, limit=100)
    return [record.candidate_id for record in page.items]


def _assert_pair_intact(repos: Repos, pair: Pair) -> None:
    """組のデータが、保存したとおりに取得・一覧・検索できる。"""
    scope, pid = pair.scope, pair.project_id
    assert repos.projects.get_project(scope, pid) is not None
    assert repos.projects.get_event(scope, pid, pair.event_id) is not None
    assert [i.key for i in repos.projects.list_info(scope, Target(pid)) or []] == ["会場"]
    assert [d.document_id for d in repos.projects.list_documents(scope, Target(pid)) or []] == [
        pair.document_id
    ]
    # Tag 検索は、同じタグを持つ他の組の Project を含まない
    found = repos.projects.list_projects(scope, [pair.tag], 100, None)
    assert [p.project_id for p in found.items] == [pid]
    events = repos.projects.search_events(scope, [pair.tag], 100, None)
    assert [e.event_id for e in events.items] == [pair.event_id]
    assert repos.projects.load_context_sources(scope, pid, pair.event_id) is not None
    job = repos.jobs.get_job(scope, pid, pair.job_id)
    assert job is not None and (job.api_client_id, job.owner_id) == pair.key
    for candidate_id in pair.candidate_ids:
        stored = repos.jobs.get_candidate(scope, pid, candidate_id)
        assert stored is not None and (stored.client_id, stored.owner_id) == pair.key
    listed = repos.jobs.list_job_candidates(scope, pid, pair.job_id)
    assert sorted(s.candidate.candidate_id for s in listed) == sorted(pair.candidate_ids)
    assert sorted(_history_ids(repos, scope, pid)) == sorted(pair.candidate_ids)


def _assert_pair_project_invisible(repos: Repos, pair: Pair) -> None:
    """Project の根が削除済みなら、Project とその配下に到達する入口がすべて空になる。"""
    scope, pid = pair.scope, pair.project_id
    assert repos.projects.get_project(scope, pid) is None
    assert repos.projects.get_event(scope, pid, pair.event_id) is None
    assert repos.projects.list_info(scope, Target(pid)) is None
    assert repos.projects.list_documents(scope, Target(pid)) is None
    assert repos.projects.list_events(scope, pid, [], 100, None) is None
    assert repos.projects.load_context_sources(scope, pid, None) is None
    assert repos.projects.list_projects(scope, [pair.tag], 100, None).items == ()
    assert repos.projects.search_events(scope, [pair.tag], 100, None).items == ()


@_PROPERTY_SETTINGS
@given(pairs=saved_pairs())
def test_reads_return_only_own_pair_data(repos: Repos, pairs: list[Pair]) -> None:
    """Property 9: Owner・API_Client による区分は保たれる
    **Validates: Requirements 1.5, 1.6, 8.1, 8.12, 11.2, 21.1**
    取得・一覧・Tag 検索・履歴の検索は、その組のデータだけを返す。他の組の ID は、
    存在しない ID と同じく None または空になる。
    """
    for pair in pairs:
        _save(repos, pair)
    for pair in pairs:
        _assert_pair_intact(repos, pair)
        for other in pairs:
            if other.key == pair.key:
                continue
            scope = pair.scope
            assert repos.projects.get_project(scope, other.project_id) is None
            assert repos.projects.get_event(scope, other.project_id, other.event_id) is None
            assert repos.projects.list_info(scope, Target(other.project_id)) is None
            assert repos.jobs.get_job(scope, other.project_id, other.job_id) is None
            assert repos.jobs.list_job_candidates(scope, other.project_id, other.job_id) == []
            for candidate_id in other.candidate_ids:
                assert repos.jobs.get_candidate(scope, other.project_id, candidate_id) is None
            assert _history_ids(repos, scope, other.project_id) == []


@_PROPERTY_SETTINGS
@given(pairs=saved_pairs(), data=st.data())
def test_owner_deletion_affects_only_own_pair(
    repos: Repos, pairs: list[Pair], data: st.DataObject
) -> None:
    """Property 9: Owner・API_Client による区分は保たれる
    **Validates: Requirements 1.11, 8.1, 21.1**
    ある組の Owner 単位の削除は、その組の Project を不可視にする。Owner_ID が同じで
    API_Client が異なる組を含め、他の組は変わらない。
    """
    for pair in pairs:
        _save(repos, pair)
    target = data.draw(st.sampled_from(pairs))
    marked = repos.projects.mark_owner_deleted(target.scope, BASE_TIME + timedelta(days=30))
    assert marked == 1
    _assert_pair_project_invisible(repos, target)
    for pair in pairs:
        if pair.key != target.key:
            _assert_pair_intact(repos, pair)
