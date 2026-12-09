"""Property 10: 論理削除後の Candidate と Job はどの操作からも見えない。

**Validates: Requirements 13.8, 21.7**

Owner 単位の論理削除（mark_owner_deleted）の受付時点までに作成された Job と Candidate、
および Content_Policy 違反で除いた Candidate（mark_candidates_hidden）は、
Job_ID による取得、Message_History の検索、Candidate の取得、Job の Candidate 一覧の
どれにも現れない。受付より後に作成したデータ、他の Owner、他の API_Client のデータは
見えたままである。削除済みの Job に対する冪等性の再送は DELETED になる。

方式: moto のテーブルをモジュール単位で 1 つ作り、各例では例ごとに一意な
client_id・owner_id を使うので、例どうしは干渉しない。moto への書き込みが多いため、
このファイルに限り ``max_examples=50`` を個別に指定する（共通プロファイルの 200 例では遅い）。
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

from message_api.api.dispatcher import CallerContext
from message_api.app.job_query import get_generation_job
from message_api.domain.enums import GenerationMode, JobStatus, MessageType
from message_api.domain.errors import ApiError
from message_api.domain.idempotency import IdemOutcome, request_fingerprint
from message_api.domain.models import (
    Candidate,
    GenerationJob,
    JobInput,
    StyleParameters,
)
from message_api.infra.idempotency_store import DynamoIdempotencyStore
from message_api.infra.job_repository import DynamoJobRepository

TABLE_NAME = "message-api-property-10"
BASE = datetime(2025, 1, 1, 0, 0, 0, tzinfo=UTC)
# 削除の受付時点。これまでに作成したデータが削除の対象になる
ACCEPTED_AT = BASE + timedelta(days=1)
# 受付より後に作成するデータの時刻
AFTER = BASE + timedelta(days=2)

_counter = itertools.count()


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
    """保存したデータの識別子（Job とその Candidate）。"""

    job_id: str
    status: JobStatus
    candidate_ids: tuple[str, ...]


def _save(
    repo: DynamoJobRepository,
    client_id: str,
    owner_id: str,
    spec: tuple[JobStatus, int],
    created_at: datetime,
    index: int,
) -> Stored:
    """Job 1 件と Candidate n 件を保存する。ID は呼び出しごとに一意になる。"""
    status, count = spec
    serial = next(_counter)
    job_id = f"job-{serial}-{index}"
    job = GenerationJob(
        job_id=job_id,
        api_client_id=client_id,
        owner_id=owner_id,
        status=status,
        message_type=MessageType.SNS_POST,
        generation_mode=GenerationMode.GENERATE,
        platform="x",
        input=JobInput(candidate_count=count),
        style_parameters=StyleParameters("casual", "polite", "short", "few", count, "ja"),
        created_at=created_at,
        updated_at=created_at,
    )
    repo.put_job(client_id, owner_id, job, ttl_days=30)
    candidate_ids = tuple(f"cand-{serial}-{index}-{n}" for n in range(count))
    candidates = [
        Candidate(candidate_id=cid, body=f"本文{cid}", hashtags=(), length=10, warnings=())
        for cid in candidate_ids
    ]
    repo.put_candidates(
        client_id,
        owner_id,
        job_id,
        candidates,
        event_ref=None,
        platform="x",
        created_at=created_at,
        ttl_days=30,
    )
    return Stored(job_id, status, candidate_ids)


def _save_all(
    repo: DynamoJobRepository,
    client_id: str,
    owner_id: str,
    specs: list[tuple[JobStatus, int]],
    base: datetime,
) -> list[Stored]:
    # 同時刻にならないよう、Job ごとに 1 分ずつずらす
    return [
        _save(repo, client_id, owner_id, spec, base + timedelta(minutes=i), i)
        for i, spec in enumerate(specs)
    ]


def _searched_ids(repo: DynamoJobRepository, client_id: str, owner_id: str) -> set[str]:
    page = repo.search_candidates(client_id, owner_id, limit=100)
    return {record.candidate_id for record in page.items}


def _listed_ids(repo: DynamoJobRepository, client_id: str, owner_id: str, job_id: str) -> set[str]:
    return {s.candidate.candidate_id for s in repo.list_job_candidates(client_id, owner_id, job_id)}


def _assert_job_hidden(
    repo: DynamoJobRepository, client_id: str, owner_id: str, stored: Stored
) -> None:
    """Job と Candidate が、取得・検索・一覧のどれにも現れないことを確かめる。"""
    caller = CallerContext(api_client_id=client_id)
    assert repo.get_job(stored.job_id, client_id) is None
    with pytest.raises(ApiError) as info:
        get_generation_job(repo, caller, stored.job_id)
    assert info.value.http_status == 404
    assert repo.list_job_candidates(client_id, owner_id, stored.job_id) == []
    searched = _searched_ids(repo, client_id, owner_id)
    for candidate_id in stored.candidate_ids:
        assert repo.get_candidate(candidate_id, client_id) is None
        assert candidate_id not in searched


def _assert_job_visible(
    repo: DynamoJobRepository, client_id: str, owner_id: str, stored: Stored
) -> None:
    """Job と Candidate が、取得・検索・一覧のすべてで見えることを確かめる。"""
    job = repo.get_job(stored.job_id, client_id)
    assert job is not None
    assert job.status is stored.status
    if stored.status is not JobStatus.FAILED:
        # failed の Result_Envelope は error が必要で、このテストの Job は error を持たない
        response = get_generation_job(repo, CallerContext(api_client_id=client_id), stored.job_id)
        assert response.status == 200
    assert _listed_ids(repo, client_id, owner_id, stored.job_id) == set(stored.candidate_ids)
    searched = _searched_ids(repo, client_id, owner_id)
    for candidate_id in stored.candidate_ids:
        assert repo.get_candidate(candidate_id, client_id) is not None
        assert candidate_id in searched


# Job の状態と Candidate の件数の組（queued/processing/succeeded/failed を含む）
job_specs = st.lists(
    st.tuples(st.sampled_from(list(JobStatus)), st.integers(min_value=1, max_value=3)),
    min_size=1,
    max_size=4,
)


def _new_ids() -> tuple[str, str]:
    serial = next(_counter)
    return f"client-{serial}", f"owner-{serial}"


@settings(max_examples=50, deadline=None)
@given(before=job_specs, after=job_specs)
def test_owner_deletion_hides_accepted_data_only(
    table: Any, before: list[tuple[JobStatus, int]], after: list[tuple[JobStatus, int]]
) -> None:
    """Property 10: 論理削除後の Candidate と Job はどの操作からも見えない。

    **Validates: Requirements 13.8, 21.7**

    受付までに作成したデータは見えなくなり、受付より後のデータ、他の Owner、
    他の API_Client のデータは見えたまま。同じ Owner の再削除は 0 件で、結果は変わらない。
    """
    repo = DynamoJobRepository(table)
    client_id, owner_id = _new_ids()
    other_owner = f"{owner_id}-other"
    other_client = f"{client_id}-other"

    deleted = _save_all(repo, client_id, owner_id, before, BASE)
    # 他の Owner と他の API_Client は、同じ時期に作ったデータでも削除の対象外
    others = _save_all(repo, client_id, other_owner, before, BASE)
    foreign = _save_all(repo, other_client, owner_id, before, BASE)
    for stored in deleted:
        _assert_job_visible(repo, client_id, owner_id, stored)

    expected = len(deleted) + sum(len(s.candidate_ids) for s in deleted)
    marked = repo.mark_owner_deleted(client_id, owner_id, deleted_at=ACCEPTED_AT)
    assert marked == expected

    # 受付より後に作成したデータは、削除の対象にならない
    later = _save_all(repo, client_id, owner_id, after, AFTER)

    for stored in deleted:
        _assert_job_hidden(repo, client_id, owner_id, stored)
    for stored in later:
        _assert_job_visible(repo, client_id, owner_id, stored)
    for stored in others:
        _assert_job_visible(repo, client_id, other_owner, stored)
    for stored in foreign:
        _assert_job_visible(repo, other_client, owner_id, stored)

    # 削除は冪等: 同じ受付時点でもう一度削除しても、件数は 0 で結果は変わらない
    assert repo.mark_owner_deleted(client_id, owner_id, deleted_at=ACCEPTED_AT) == 0
    for stored in deleted:
        _assert_job_hidden(repo, client_id, owner_id, stored)
    for stored in later:
        _assert_job_visible(repo, client_id, owner_id, stored)
    # 検索結果は、削除後に作成した分だけになる
    expected_visible = {cid for s in later for cid in s.candidate_ids}
    assert _searched_ids(repo, client_id, owner_id) == expected_visible


@settings(max_examples=50, deadline=None)
@given(specs=job_specs, data=st.data())
def test_hidden_candidates_are_invisible(
    table: Any, specs: list[tuple[JobStatus, int]], data: st.DataObject
) -> None:
    """Property 10: 論理削除後の Candidate と Job はどの操作からも見えない。

    **Validates: Requirements 13.8, 21.7**

    Content_Policy 違反で除いた Candidate（mark_candidates_hidden）は、取得・検索・
    Job の Candidate 一覧のどれにも現れない。除いていない Candidate と Job は見えたまま。
    """
    repo = DynamoJobRepository(table)
    client_id, owner_id = _new_ids()
    stored_jobs = _save_all(repo, client_id, owner_id, specs, BASE)
    all_ids = [cid for s in stored_jobs for cid in s.candidate_ids]
    hidden = data.draw(st.lists(st.sampled_from(all_ids), min_size=1, unique=True))

    marked = repo.mark_candidates_hidden(client_id, owner_id, hidden, hidden_at=ACCEPTED_AT)
    assert marked == len(hidden)
    # 別の API_Client や Owner を指定しても何も起きず、再実行も 0 件
    assert repo.mark_candidates_hidden(client_id, owner_id, hidden, hidden_at=ACCEPTED_AT) == 0
    assert repo.mark_candidates_hidden(client_id, f"{owner_id}-x", all_ids, hidden_at=BASE) == 0

    searched = _searched_ids(repo, client_id, owner_id)
    for cid in all_ids:
        if cid in hidden:
            assert repo.get_candidate(cid, client_id) is None
            assert cid not in searched
        else:
            assert repo.get_candidate(cid, client_id) is not None
            assert cid in searched
    for stored in stored_jobs:
        listed = _listed_ids(repo, client_id, owner_id, stored.job_id)
        assert listed == set(stored.candidate_ids) - set(hidden)
        # Job 自体は削除していないので見える
        assert repo.get_job(stored.job_id, client_id) is not None


@settings(max_examples=50, deadline=None)
@given(
    kind=st.sampled_from(["succeeded", "failed", "in_progress"]),
    status=st.sampled_from(list(JobStatus)),
)
def test_idempotent_resend_after_deletion_is_deleted(
    table: Any, kind: str, status: JobStatus
) -> None:
    """Property 10: 論理削除後の Candidate と Job はどの操作からも見えない。

    **Validates: Requirements 13.8, 21.7**

    削除済みの Job に対する冪等性の再送は、記録の状態（succeeded、retryable=false の
    failed、処理中）にかかわらず DELETED になる。削除前は DELETED にならない。
    """
    repo = DynamoJobRepository(table)
    store = DynamoIdempotencyStore(table)
    client_id, owner_id = _new_ids()
    key = f"idem-{client_id}"
    operation = "generate"
    request_hash = request_fingerprint(operation, {"owner_id": owner_id})
    now = BASE + timedelta(hours=1)

    stored = _save(repo, client_id, owner_id, (status, 1), BASE, 0)
    assert store.begin(client_id, key, operation, request_hash, now=now).outcome is (
        IdemOutcome.PROCEED
    )
    store.attach_job(client_id, key, stored.job_id, now=now)
    if kind == "succeeded":
        store.record_result(client_id, key, stored.job_id, "succeeded")
    elif kind == "failed":
        store.record_result(
            client_id,
            key,
            stored.job_id,
            "failed",
            http_status=500,
            error_code="internal_error",
            retryable=False,
        )

    def is_deleted(job_id: str) -> bool:
        return repo.get_job(job_id, client_id) is None

    before = store.begin(
        client_id, key, operation, request_hash, now=now, is_job_deleted=is_deleted
    )
    assert before.outcome is not IdemOutcome.DELETED

    repo.mark_owner_deleted(client_id, owner_id, deleted_at=ACCEPTED_AT, as_of=ACCEPTED_AT)
    after = store.begin(client_id, key, operation, request_hash, now=now, is_job_deleted=is_deleted)
    assert after.outcome is IdemOutcome.DELETED
    assert after.job_id == stored.job_id


def test_deleting_owner_without_data_is_noop(table: Any) -> None:
    """Property 10: 論理削除後の Candidate と Job はどの操作からも見えない。

    **Validates: Requirements 13.8, 21.7**

    対象のデータがない Owner の削除は例外にならず、0 件を返す（要件 21.9）。
    """
    repo = DynamoJobRepository(table)
    client_id, owner_id = _new_ids()
    assert repo.mark_owner_deleted(client_id, owner_id, deleted_at=ACCEPTED_AT) == 0
