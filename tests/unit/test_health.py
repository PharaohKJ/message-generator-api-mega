"""ヘルスチェックの単体テスト（要件 23.6、23.8、23.9、24.6）。"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.app.health import check_health
from message_api.infra.health_probe import (
    DynamoHealthProbe,
    build_probe_config,
    load_startup_requirements,
)


class FakeProbe:
    """結果または例外を返すプローブのフェイク。"""

    def __init__(self, result: bool = True, error: Exception | None = None) -> None:
        self._result = result
        self._error = error

    def check(self) -> bool:
        if self._error is not None:
            raise self._error
        return self._result


class FakeModel:
    """呼ばれたら記録する生成モデルのフェイク。"""

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, *_: object, **__: object) -> None:
        self.calls += 1


def test_正常なら200で状態とサービス名と版だけを返す() -> None:
    response = check_health(FakeProbe(True))
    assert response.status == 200
    assert response.body["status"] == "ok"
    assert set(response.body) == {"status", "service", "version"}


def test_読み書きできないとき503を返す() -> None:
    response = check_health(FakeProbe(False))
    assert response.status == 503
    assert response.body["status"] == "unavailable"
    # 共通のエラー形式（要件 14.1）も持つ
    assert response.body["error_code"] == "service_unavailable"
    assert response.body["retryable"] is True
    assert response.body["job_id"] is None
    assert response.body["errors"] == []
    assert {"service", "version"} <= set(response.body)


@pytest.mark.parametrize("error", [TimeoutError("timeout"), RuntimeError("secret-table-name")])
def test_プローブが例外のとき503を返し例外の内容を応答に含めない(error: Exception) -> None:
    response = check_health(FakeProbe(error=error))
    assert response.status == 503
    assert "secret-table-name" not in json.dumps(response.body)


def test_起動時の読み込み失敗があると503でログに名前が出て応答には出ない(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR):
        response = check_health(FakeProbe(True), startup_errors=("api-token-secret",))
    assert response.status == 503
    assert "api-token-secret" in caplog.text
    assert "api-token-secret" not in json.dumps(response.body)


def test_生成モデルを呼び出さない() -> None:
    model = FakeModel()
    check_health(FakeProbe(True))
    check_health(FakeProbe(False))
    assert model.calls == 0


def test_load_startup_requirementsは失敗した名前だけを集める(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def fail() -> object:
        raise RuntimeError("値は secret-value")

    with caplog.at_level(logging.ERROR):
        status = load_startup_requirements({"ok-item": lambda: "value-1", "bad-item": fail})
    assert status.failed_names == ("bad-item",)
    assert not status.ok
    assert "bad-item" in caplog.text
    assert "secret-value" not in caplog.text
    assert "value-1" not in caplog.text
    assert load_startup_requirements({"a": lambda: 1}).ok


@pytest.fixture
def table() -> Iterator[Any]:
    """プローブ用の設定で作った moto のテーブル。"""
    with mock_aws():
        boto3.resource("dynamodb", region_name="ap-northeast-1").create_table(
            TableName="health-test",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        resource = boto3.resource(
            "dynamodb", region_name="ap-northeast-1", config=build_probe_config()
        )
        yield resource.Table("health-test")


def test_DynamoHealthProbeは読み書きできるとき成功する(table: Any) -> None:
    assert DynamoHealthProbe(table).check() is True
    item = table.get_item(Key={"PK": "HEALTH", "SK": "PROBE"}).get("Item")
    assert item is not None and "ttl" in item


def test_DynamoHealthProbeはテーブルがないとき失敗する() -> None:
    with mock_aws():
        resource = boto3.resource(
            "dynamodb", region_name="ap-northeast-1", config=build_probe_config()
        )
        probe = DynamoHealthProbe(resource.Table("missing-table"))
        assert probe.check() is False
        assert check_health(probe).status == 503
