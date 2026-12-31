"""旧版のキー構造の項目を、dev のテーブルから削除するコマンド。

構造の作り直し（Project 配下のキー）の前に作った Job と Candidate は、SK の形が違うので
新しいコードは読まない。削除ワーカーが誤って扱わないよう、新しいコードをデプロイする前に消す。

対象は ``SK`` が ``JOB#`` または ``CAND#`` で始まる項目だけ。
``PROFILE``、``QUOTA#``、``IDEM`` など、それ以外の項目（API_Client、日次カウンタ、冪等性）は残す。
新しい構造の項目は、Project の根が ``PROJECT#``、配下（Event、Info、Document、Job、Candidate）が
``PD#``、Tag の索引が ``TAGP#`` と ``TAGE#`` で始まるので対象にならない。

使い方（AWS の認証情報と、テーブルの読み書き権限がある環境で実行する）:
    python scripts/purge_legacy_items.py --env dev --dry-run   # 件数だけを表示する
    python scripts/purge_legacy_items.py --env dev             # 削除する

``--env`` は ``dev`` だけを受け付ける（stg と prod は対象外）。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# cdk/ 直下の config を import できるようにする
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import get_env_config  # noqa: E402

# 東京リージョン（要件のリージョン固定）
REGION = "ap-northeast-1"
# 削除する旧項目の SK の接頭辞
LEGACY_PREFIXES = ("JOB#", "CAND#")
ALLOWED_ENV = "dev"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="旧版のキー構造の項目（JOB#、CAND#）を削除する")
    parser.add_argument("--env", required=True, help=f"環境名（{ALLOWED_ENV} だけ）")
    parser.add_argument("--table-name", default=None, help="省略すると message-api-<env>")
    parser.add_argument("--region", default=REGION)
    parser.add_argument("--dry-run", action="store_true", help="削除せず、件数だけを表示する")
    return parser


def purge(table: Any, *, dry_run: bool) -> dict[str, int]:
    """旧項目を Scan で探して削除する。接頭辞ごとの件数を返す（dry_run では削除しない）。"""
    counts = dict.fromkeys(LEGACY_PREFIXES, 0)
    scan_kwargs: dict[str, Any] = {
        "FilterExpression": "begins_with(SK, :job) OR begins_with(SK, :cand)",
        "ExpressionAttributeValues": {":job": LEGACY_PREFIXES[0], ":cand": LEGACY_PREFIXES[1]},
        "ProjectionExpression": "PK, SK",
    }
    while True:
        page = table.scan(**scan_kwargs)
        items = page.get("Items", [])
        for item in items:
            for prefix in LEGACY_PREFIXES:
                if item["SK"].startswith(prefix):
                    counts[prefix] += 1
        if not dry_run and items:
            with table.batch_writer() as batch:
                for item in items:
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
        last = page.get("LastEvaluatedKey")
        if last is None:
            return counts
        scan_kwargs["ExclusiveStartKey"] = last


def open_table(table_name: str, region: str) -> Any:
    import boto3

    return boto3.resource("dynamodb", region_name=region).Table(table_name)


def main(argv: Sequence[str] | None = None, *, table: Any = None) -> int:
    """``table`` はテスト用。省略すると環境のテーブルに接続する。"""
    args = build_parser().parse_args(argv)
    try:
        env_config = get_env_config(args.env)
    except ValueError as error:
        print(f"引数の誤り: {error}", file=sys.stderr)
        return EXIT_USAGE
    if env_config.name != ALLOWED_ENV:
        print(f"引数の誤り: --env は {ALLOWED_ENV} だけを指定できます", file=sys.stderr)
        return EXIT_USAGE
    try:
        if table is None:
            table = open_table(args.table_name or f"message-api-{env_config.name}", args.region)
        counts = purge(table, dry_run=args.dry_run)
    except Exception as error:
        print(f"失敗しました: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_FAILED
    verb = "削除対象" if args.dry_run else "削除"
    for prefix, count in counts.items():
        print(f"{verb}: SK が {prefix} で始まる項目 {count} 件")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
