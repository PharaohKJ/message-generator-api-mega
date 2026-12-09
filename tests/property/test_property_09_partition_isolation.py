"""Property 9: Owner・API_Client による区分は保たれる

**Validates: Requirements 1.5, 1.6, 1.11, 8.1, 8.12, 11.2, 21.1**

複数の (API_Client, Owner_ID) の組にデータを保存した後、ある組での取得・Job の Candidate 一覧・
検索・論理削除が、その組に属するデータだけを対象にすることを確かめる。
Owner_ID が同じで API_Client が異なる組を必ず含める。

方式: moto のテーブルはモジュール単位の fixture で 1 つだけ作る。各例では例ごとに一意な
接頭辞を client_id・job_id・candidate_id に付け、例どうしが干渉しないようにする。
例の数はこのファイルに限り ``max_examples=50`` にする（保存と取得の往復が重いため）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from moto import mock_aws

from message_api.domain.enums import GenerationMode, JobStatus, MessageType
from message_api.domain.models import Candidate, GenerationJob, JobInput, StyleParameters
from message_api.infra.job_repository import DynamoJobRepository

TABLE_NAME = "message-api-property-09"
BASE_TIME = datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC)
# Retention 中であることを表す保持日数（採用状態は Message_API には存在しない）
TTL_DAYS = 30
_PROPERTY_SETTINGS = settings(max_examples=50, deadline=None)


@pytest.fixture(scope="module")
def repo() -> Iterator[DynamoJobRepository]:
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
        yield DynamoJobRepository(table, cursor_secret=b"property-09-secret")


class Pair:
    """1 組の (API_Client, Owner_ID) と、保存したデータの識別子。"""

    def __init__(self, client_id: str, owner_id: str, index: int, count: int, minutes: int) -> None:
        self.client_id = client_id
        self.owner_id = owner_id
        self.job_id = f"{client_id}-{owner_id}-job-{index}"
        self.candidate_ids = [f"{client_id}-{owner_id}-cand-{index}-{i}" for i in range(count)]
        self.created_at = BASE_TIME + timedelta(minutes=minutes)

    @property
    def key(self) -> tuple[str, str]:
        return (self.client_id, self.owner_id)


def _make_job(pair: Pair) -> GenerationJob:
    return GenerationJob(
        job_id=pair.job_id,
        api_client_id=pair.client_id,
        owner_id=pair.owner_id,
        status=JobStatus.SUCCEEDED,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(candidate_count=len(pair.candidate_ids)),
        style_parameters=StyleParameters("casual", "polite", "short", "few", 2, "ja"),
        created_at=pair.created_at,
        updated_at=pair.created_at,
    )


def _make_candidate(candidate_id: str) -> Candidate:
    body = f"本文 {candidate_id}"
    return Candidate(
        candidate_id=candidate_id,
        body=body,
        hashtags=(),
        length=len(body),
        warnings=(),
    )


def _save(repo: DynamoJobRepository, pair: Pair) -> None:
    repo.put_job(pair.client_id, pair.owner_id, _make_job(pair), ttl_days=TTL_DAYS)
    repo.put_candidates(
        pair.client_id,
        pair.owner_id,
        pair.job_id,
        [_make_candidate(cid) for cid in pair.candidate_ids],
        event_ref=None,
        platform="x",
        created_at=pair.created_at,
        ttl_days=TTL_DAYS,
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


def _search_ids(repo: DynamoJobRepository, client_id: str, owner_id: str) -> list[str]:
    page = repo.search_candidates(client_id, owner_id, limit=100)
    return [record.candidate_id for record in page.items]


def _assert_pair_intact(repo: DynamoJobRepository, pair: Pair) -> None:
    """組のデータが、保存したとおりに取得・一覧・検索できる。"""
    job = repo.get_job(pair.job_id, pair.client_id)
    assert job is not None
    assert (job.api_client_id, job.owner_id) == pair.key
    for candidate_id in pair.candidate_ids:
        stored = repo.get_candidate(candidate_id, pair.client_id)
        assert stored is not None
        assert (stored.client_id, stored.owner_id) == pair.key
    listed = repo.list_job_candidates(pair.client_id, pair.owner_id, pair.job_id)
    assert sorted(s.candidate.candidate_id for s in listed) == sorted(pair.candidate_ids)
    assert sorted(_search_ids(repo, pair.client_id, pair.owner_id)) == sorted(pair.candidate_ids)


def _assert_pair_absent(repo: DynamoJobRepository, pair: Pair) -> None:
    """組のデータが、存在しない場合と同じ形（None または空）になる。"""
    assert repo.get_job(pair.job_id, pair.client_id) is None
    for candidate_id in pair.candidate_ids:
        assert repo.get_candidate(candidate_id, pair.client_id) is None
    assert repo.list_job_candidates(pair.client_id, pair.owner_id, pair.job_id) == []
    assert _search_ids(repo, pair.client_id, pair.owner_id) == []


@_PROPERTY_SETTINGS
@given(pairs=saved_pairs())
def test_reads_return_only_own_pair_data(repo: DynamoJobRepository, pairs: list[Pair]) -> None:
    """Property 9: Owner・API_Client による区分は保たれる

    **Validates: Requirements 1.5, 1.6, 8.1, 8.12, 11.2, 21.1**

    取得・Job の Candidate 一覧・検索は、その組のデータだけを返す。採用状態を持たない
    Message_API では、保存した Candidate は保持期間中ずっと取得・検索の対象になる。
    """
    for pair in pairs:
        _save(repo, pair)

    for pair in pairs:
        _assert_pair_intact(repo, pair)
        for other in pairs:
            if other.key == pair.key:
                continue
            # 他の API_Client の ID は、存在しない ID と同じく None になる
            if other.client_id != pair.client_id:
                assert repo.get_job(other.job_id, pair.client_id) is None
                for candidate_id in other.candidate_ids:
                    assert repo.get_candidate(candidate_id, pair.client_id) is None
            # 同じ API_Client でも、別の Owner の Job には Candidate 一覧が空になる
            assert repo.list_job_candidates(pair.client_id, pair.owner_id, other.job_id) == []
            # 検索結果に他の組の Candidate は含まれない
            found = set(_search_ids(repo, pair.client_id, pair.owner_id))
            assert found.isdisjoint(other.candidate_ids)


@_PROPERTY_SETTINGS
@given(pairs=saved_pairs(), data=st.data())
def test_logical_delete_affects_only_own_pair(
    repo: DynamoJobRepository, pairs: list[Pair], data: st.DataObject
) -> None:
    """Property 9: Owner・API_Client による区分は保たれる

    **Validates: Requirements 1.11, 8.1, 21.1**

    ある組の論理削除は、その組のデータだけを不可視にする。Owner_ID が同じで
    API_Client が異なる組を含め、他の組は変わらない。
    """
    for pair in pairs:
        _save(repo, pair)
    target = data.draw(st.sampled_from(pairs))

    deleted_at = BASE_TIME + timedelta(days=30)
    marked = repo.mark_owner_deleted(target.client_id, target.owner_id, deleted_at=deleted_at)
    assert marked == 1 + len(target.candidate_ids)

    _assert_pair_absent(repo, target)
    for pair in pairs:
        if pair.key != target.key:
            _assert_pair_intact(repo, pair)
