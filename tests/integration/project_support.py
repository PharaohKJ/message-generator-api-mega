"""ProjectRepository のテストで共有する部品（moto のテーブル、ID と日時の採番、組み立て）。"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from moto import mock_aws

from message_api.domain.models import Document, Event, InfoItem, Project, Scope
from message_api.infra.project_repository import DynamoProjectRepository

TABLE_NAME = "message-api-project-test"
SECRET = b"test-cursor-secret"
BASE = datetime(2026, 1, 1, tzinfo=UTC)
SCOPE = Scope("client-a", "owner-1")


def create_table() -> Any:
    """cdk の data_stack と同じキーと GSI を持つテーブルを作る（mock_aws の中で呼ぶ）。"""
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
    return resource.Table(TABLE_NAME)


@contextmanager
def repository() -> Iterator[DynamoProjectRepository]:
    """moto のテーブルと ProjectRepository を作る（property テストの本体で使う）。"""
    with mock_aws():
        yield DynamoProjectRepository(create_table(), cursor_secret=SECRET)


class Factory:
    """ID は ``<接頭辞>_<10 桁の連番>``（辞書順が作成順）、日時は連番ごとに 1 秒進める。"""

    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def _next(self) -> int:
        return next(self._counter)

    def project(self, name: str = "夏祭り", tags: tuple[str, ...] = ()) -> Project:
        n = self._next()
        at = BASE + timedelta(seconds=n)
        return Project(f"prj_{n:010d}", name, tags, 1, at, at)

    def event(
        self,
        project_id: str,
        name: str = "前夜祭",
        tags: tuple[str, ...] = (),
        starts_at: datetime | None = None,
        ends_at: datetime | None = None,
    ) -> Event:
        n = self._next()
        at = BASE + timedelta(seconds=n)
        return Event(f"evt_{n:010d}", project_id, name, starts_at, ends_at, tags, 1, at, at)

    def document(self, title: str = "概要", body: str = "本文") -> Document:
        n = self._next()
        at = BASE + timedelta(seconds=n)
        return Document(f"doc_{n:010d}", title, body, at, at)

    def now(self) -> datetime:
        return BASE + timedelta(seconds=self._next())


def info(key: str, value: str = "v", at: datetime = BASE) -> InfoItem:
    return InfoItem(key, value, at, at)
