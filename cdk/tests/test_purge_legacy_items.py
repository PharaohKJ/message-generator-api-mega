"""purge_legacy_items.py のテスト（moto の DynamoDB）。"""

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import purge_legacy_items  # noqa: E402


@pytest.fixture
def table():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
        created = resource.create_table(
            TableName="message-api-dev",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield created


LEGACY = [
    ("OWNER#c1#o1", "JOB#job_1"),
    ("OWNER#c1#o1", "JOB#job_2"),
    ("OWNER#c1#o1", "CAND#cand_1"),
    ("OWNER#c2#o9", "CAND#cand_2"),
]
KEPT = [
    ("CLIENT#c1", "PROFILE"),
    ("CLIENT#c1", "QUOTA#2026-05-01"),
    ("IDEM#c1#k", "IDEM"),
    ("OWNER#c1#o1", "PRJ#prj_1"),
    ("OWNER#c1#o1", "PD#prj_1#JOB#2026-05-01#job_3"),
    ("OWNER#c1#o1", "PD#prj_1#CAND#2026-05-01#cand_3"),
    ("OWNER#c1#o1", "PD#prj_1#INFO#会場"),
]


def _keys(table) -> set[tuple[str, str]]:
    items = table.scan()["Items"]
    return {(item["PK"], item["SK"]) for item in items}


def _fill(table) -> None:
    for pk, sk in LEGACY + KEPT:
        table.put_item(Item={"PK": pk, "SK": sk})


def test_旧項目だけが消え_それ以外は残る(table) -> None:
    _fill(table)
    assert purge_legacy_items.main(["--env", "dev"], table=table) == 0
    assert _keys(table) == set(KEPT)


def test_dry_run_は件数を表示するだけで消さない(table, capsys) -> None:
    _fill(table)
    assert purge_legacy_items.main(["--env", "dev", "--dry-run"], table=table) == 0
    assert _keys(table) == set(LEGACY + KEPT)
    out = capsys.readouterr().out
    assert "JOB# で始まる項目 2 件" in out
    assert "CAND# で始まる項目 2 件" in out


def test_ページをまたぐ件数でも全部消える(table) -> None:
    for number in range(30):
        table.put_item(Item={"PK": "OWNER#c1#o1", "SK": f"JOB#job_{number}", "pad": "x" * 100_000})
    table.put_item(Item={"PK": "CLIENT#c1", "SK": "PROFILE"})
    counts = purge_legacy_items.purge(table, dry_run=False)
    assert counts == {"JOB#": 30, "CAND#": 0}
    assert _keys(table) == {("CLIENT#c1", "PROFILE")}


@pytest.mark.parametrize("env", ["stg", "prod"])
def test_dev_以外は拒否する(table, env: str) -> None:
    _fill(table)
    assert purge_legacy_items.main(["--env", env], table=table) == 2
    assert _keys(table) == set(LEGACY + KEPT)


def test_未知の環境は引数の誤り(table) -> None:
    assert purge_legacy_items.main(["--env", "qa"], table=table) == 2


def test_テーブルの失敗は終了コード_1(capsys) -> None:
    class Broken:
        def scan(self, **_kwargs):
            raise RuntimeError("boom")

    assert purge_legacy_items.main(["--env", "dev"], table=Broken()) == 1
