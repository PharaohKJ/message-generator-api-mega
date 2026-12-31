"""DynamoProjectRepository の、取り消しと一時的な障害の扱いの結合テスト。

moto は、同時の書き込みとの競合（TransactionConflict）とスロットリングを起こさない。そこで、
moto のクライアントとテーブルを包み、決めた回数だけ DynamoDB と同じ形の ClientError を送出させて
確かめる（design「操作ごとの失敗の扱い」、要件 16.6、21.6）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from botocore.exceptions import ClientError

from message_api.app.ports import (
    ConcurrentUpdateError,
    IncompleteDeletionError,
    StorageUnavailableError,
)
from message_api.domain.models import Target
from message_api.infra.project_repository import DynamoProjectRepository
from tests.integration.project_support import SCOPE, SECRET, Factory

# 1 回の取り消しを、送られた項目の一覧から作る関数
Failure = Callable[[list[dict[str, Any]]], ClientError]


def cancelled(*codes: str) -> Failure:
    """項目ごとの理由（先頭から ``codes``、足りない分は ``None``）で取り消す。"""

    def make(items: list[dict[str, Any]]) -> ClientError:
        reasons = [{"Code": codes[i] if i < len(codes) else "None"} for i in range(len(items))]
        return ClientError(
            {
                "Error": {"Code": "TransactionCanceledException", "Message": "cancelled"},
                "CancellationReasons": reasons,
            },
            "TransactWriteItems",
        )

    return make


def conflict_all(items: list[dict[str, Any]]) -> ClientError:
    """すべての項目を TransactionConflict で取り消す。"""
    return cancelled(*["TransactionConflict"] * len(items))(items)


def client_error(code: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, operation)


class FlakyClient:
    """``transact_write_items`` の最初の数回を、用意した取り消しで失敗させる。

    ほかの操作は moto に任せる。
    """

    def __init__(self, real: Any, failures: list[Failure]) -> None:
        self._real = real
        self.failures = list(failures)
        self.calls: list[list[dict[str, Any]]] = []

    def transact_write_items(self, **kwargs: Any) -> Any:
        items = kwargs["TransactItems"]
        self.calls.append(items)
        if self.failures:
            raise self.failures.pop(0)(items)
        return self._real.transact_write_items(**kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


class FailingTable:
    """指定した操作だけ ClientError を送出するテーブル。ほかは moto のテーブルに任せる。"""

    def __init__(self, real: Any, operation: str, error: ClientError) -> None:
        self._real = real
        self._operation = operation
        self._error = error

    def __getattr__(self, name: str) -> Any:
        if name == self._operation:

            def fail(**kwargs: Any) -> Any:
                raise self._error

            return fail
        return getattr(self._real, name)


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def pr(table: Any, sleeps: list[float]) -> DynamoProjectRepository:
    return DynamoProjectRepository(table, cursor_secret=SECRET, sleep=sleeps.append)


@pytest.fixture
def f() -> Factory:
    return Factory()


def flaky(pr: DynamoProjectRepository, *failures: Failure) -> FlakyClient:
    client = FlakyClient(pr._client, list(failures))
    pr._client = client
    return client


def make_projects(pr: DynamoProjectRepository, f: Factory, count: int) -> list[str]:
    ids = []
    for _ in range(count):
        project = f.project()
        pr.create_project(SCOPE, project, [])
        ids.append(project.project_id)
    return ids


# --------------------------------------------------------------------- 競合のやり直し


def test_transaction_conflict_は待ってやり直し_info_を登録できる(
    pr: DynamoProjectRepository, f: Factory, sleeps: list[float]
) -> None:
    (pid,) = make_projects(pr, f, 1)
    client = flaky(pr, cancelled("TransactionConflict"))
    result = pr.put_info(SCOPE, Target(pid), "会場", "公園", f.now())
    assert result is not None and result[1] is True
    assert len(client.calls) == 2
    assert sleeps == [0.05]


def test_transaction_conflict_が続けば_concurrent_update_error(
    pr: DynamoProjectRepository, f: Factory, sleeps: list[float]
) -> None:
    (pid,) = make_projects(pr, f, 1)
    client = flaky(pr, *[cancelled("None", "TransactionConflict")] * 3)
    with pytest.raises(ConcurrentUpdateError):
        pr.put_info(SCOPE, Target(pid), "会場", "公園", f.now())
    assert len(client.calls) == 3
    assert sleeps == [0.05, 0.1]
    assert pr.get_info(SCOPE, Target(pid), "会場") is None


@pytest.mark.parametrize("operation", ["update_project", "create_event", "create_document"])
def test_ほかの書き込みも_transaction_conflict_でやり直す(
    pr: DynamoProjectRepository, f: Factory, operation: str
) -> None:
    (pid,) = make_projects(pr, f, 1)
    client = flaky(pr, conflict_all)
    if operation == "update_project":
        updated = pr.update_project(SCOPE, pid, "新しい名前", None, f.now())
        assert updated is not None and updated.version == 2
    elif operation == "create_event":
        assert pr.create_event(SCOPE, f.event(pid), []) is True
    else:
        assert pr.create_document(SCOPE, Target(pid), f.document()) is True
    assert len(client.calls) == 2


def test_条件の失敗は競合と混ざっても従来どおり扱う(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    """親の ConditionCheck の失敗があれば、やり直さずに「持ち主がいない」とする。"""
    (pid,) = make_projects(pr, f, 1)
    client = flaky(pr, cancelled("ConditionalCheckFailed", "TransactionConflict"))
    assert pr.put_info(SCOPE, Target(pid), "会場", "公園", f.now()) is None
    assert len(client.calls) == 1


def test_トランザクションの外の書き込みの競合は_concurrent_update_error(
    pr: DynamoProjectRepository, f: Factory, table: Any
) -> None:
    (pid,) = make_projects(pr, f, 1)
    pr.put_info(SCOPE, Target(pid), "会場", "公園", f.now())
    pr._table = FailingTable(
        table, "delete_item", client_error("TransactionConflictException", "DeleteItem")
    )
    with pytest.raises(ConcurrentUpdateError):
        pr.delete_info(SCOPE, Target(pid), "会場")


# --------------------------------------------------------------------- 一時的な障害


def test_スロットリングで取り消されたら_storage_unavailable_error(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    (pid,) = make_projects(pr, f, 1)
    client = flaky(pr, cancelled("ThrottlingError"))
    with pytest.raises(StorageUnavailableError):
        pr.create_event(SCOPE, f.event(pid), [])
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "code",
    [
        "ProvisionedThroughputExceededException",
        "ThrottlingException",
        "RequestLimitExceeded",
        "InternalServerError",
        "ServiceUnavailable",
    ],
)
def test_再試行を使い切った一時的な障害は_storage_unavailable_error(
    pr: DynamoProjectRepository, table: Any, code: str
) -> None:
    pr._table = FailingTable(table, "get_item", client_error(code, "GetItem"))
    with pytest.raises(StorageUnavailableError):
        pr.get_project(SCOPE, "prj_1")


def test_一時的でない_client_error_はそのまま送出する(
    pr: DynamoProjectRepository, table: Any
) -> None:
    pr._table = FailingTable(table, "get_item", client_error("ValidationException", "GetItem"))
    with pytest.raises(ClientError):
        pr.get_project(SCOPE, "prj_1")


# --------------------------------------------------------------------- Owner の削除


def test_owner_の削除は取り消された_100_件をやり直して印を付ける(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    ids = make_projects(pr, f, 3)
    client = flaky(pr, conflict_all)
    assert pr.mark_owner_deleted(SCOPE, f.now()) == 3
    assert len(client.calls) == 2
    assert all(pr.get_project(SCOPE, pid) is None for pid in ids)


def test_owner_の削除で根がなくなった項目は除いて残りに印を付ける(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    ids = make_projects(pr, f, 3)
    client = flaky(pr, cancelled("None", "ConditionalCheckFailed"))
    assert pr.mark_owner_deleted(SCOPE, f.now()) == 2
    assert [len(items) for items in client.calls] == [3, 2]
    assert pr.get_project(SCOPE, ids[1]) is not None  # 条件に失敗した項目は書いていない
    assert pr.get_project(SCOPE, ids[0]) is None and pr.get_project(SCOPE, ids[2]) is None


def test_owner_の削除で競合が続けば_incomplete_deletion_error_で再送すると続きを行う(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    ids = make_projects(pr, f, 3)
    flaky(pr, *[conflict_all] * 3)
    with pytest.raises(IncompleteDeletionError) as caught:
        pr.mark_owner_deleted(SCOPE, f.now())
    assert (caught.value.marked, caught.value.remaining) == (0, 3)
    assert all(pr.get_project(SCOPE, pid) is not None for pid in ids)
    assert pr.mark_owner_deleted(SCOPE, f.now()) == 3
    assert all(pr.get_project(SCOPE, pid) is None for pid in ids)


def test_owner_の削除は止める判定が真なら次の_100_件の前で止まる(
    pr: DynamoProjectRepository, f: Factory
) -> None:
    ids = make_projects(pr, f, 150)
    checks: list[int] = []

    def stop_after_first_chunk() -> bool:
        checks.append(1)
        return len(checks) > 1

    with pytest.raises(IncompleteDeletionError) as caught:
        pr.mark_owner_deleted(SCOPE, f.now(), should_stop=stop_after_first_chunk)
    assert (caught.value.marked, caught.value.remaining) == (100, 50)
    visible = [pid for pid in ids if pr.get_project(SCOPE, pid) is not None]
    assert len(visible) == 50
    assert pr.mark_owner_deleted(SCOPE, f.now()) == 50
    assert all(pr.get_project(SCOPE, pid) is None for pid in ids)
