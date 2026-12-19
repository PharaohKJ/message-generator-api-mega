"""運用者が API_Client を登録・管理するコマンド（要件 1.3、1.8、21.8、22.1、22.2）。

``message_api.app.client_admin`` の関数を、環境のテーブルに対して呼ぶだけの薄い入口。
これまで関数だけがあり、本番のテーブルに API_Client を登録する手段がなかった。

使い方（AWS の認証情報と、テーブルへの読み書き権限がある環境で実行する）:

    python scripts/manage_clients.py --env dev register --client-id rails-app
    python scripts/manage_clients.py --env dev grant --client-id rails-app \\
        --operations jobs:create jobs:read candidates:read
    python scripts/manage_clients.py --env dev set-limits --client-id rails-app \\
        --retention-days 180 --rate-limit-per-second 20 --daily-job-limit 5000
    python scripts/manage_clients.py --env dev reissue --client-id rails-app
    python scripts/manage_clients.py --env dev revoke-token --client-id rails-app --token HASH

``register`` と ``reissue`` が表示する認証情報（トークン）は、この 1 回しか表示されない。
保存するのは SHA-256 のハッシュだけなので、再表示はできない。
``register`` が表示する流量キー（usage_identifier_key）は、同じ値の API キーを作って
Usage Plan に関連付けるときに使う（cdk/README.md の「API_Client の登録」）。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

# cdk/ 直下の config を import できるようにする
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import ENV_NAMES, get_env_config  # noqa: E402
from message_api.app import client_admin  # noqa: E402
from message_api.domain.api_client import (  # noqa: E402
    ALL_OPERATIONS,
    DEFAULT_DAILY_JOB_LIMIT,
    DEFAULT_RATE_LIMIT_PER_SECOND,
    DEFAULT_RETENTION_DAYS,
)

# 東京リージョン（要件のリージョン固定）
REGION = "ap-northeast-1"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="API_Client を登録・管理する")
    parser.add_argument("--env", required=True, help=f"環境名（{', '.join(ENV_NAMES)}）")
    parser.add_argument("--table-name", default=None, help="省略すると message-api-<env>")
    parser.add_argument("--region", default=REGION)
    sub = parser.add_subparsers(dest="command", required=True)

    register = sub.add_parser("register", help="API_Client を登録し、最初の認証情報を表示する")
    register.add_argument("--client-id", required=True)
    register.add_argument("--retention-days", type=int, default=DEFAULT_RETENTION_DAYS)
    register.add_argument(
        "--rate-limit-per-second", type=int, default=DEFAULT_RATE_LIMIT_PER_SECOND
    )
    register.add_argument("--daily-job-limit", type=int, default=DEFAULT_DAILY_JOB_LIMIT)

    operations_help = f"操作名（{', '.join(sorted(ALL_OPERATIONS))}）"
    for name, help_text in (
        ("grant", "操作の呼び出しを許可する"),
        ("revoke-operations", "操作の許可を取り消す"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("--client-id", required=True)
        command.add_argument("--operations", nargs="+", required=True, help=operations_help)

    set_limits = sub.add_parser("set-limits", help="保持期間と流量の上限を設定する")
    set_limits.add_argument("--client-id", required=True)
    set_limits.add_argument("--retention-days", type=int, default=None)
    set_limits.add_argument("--rate-limit-per-second", type=int, default=None)
    set_limits.add_argument("--daily-job-limit", type=int, default=None)

    reissue = sub.add_parser("reissue", help="新しい認証情報を発行して表示する")
    reissue.add_argument("--client-id", required=True)

    revoke = sub.add_parser("revoke-token", help="認証情報を失効させる")
    revoke.add_argument("--client-id", required=True)
    revoke.add_argument("--token", required=True, help="トークン本体、またはその SHA-256（16 進）")
    return parser


def open_store(table_name: str, region: str) -> Any:
    """環境のテーブルに接続する API_Client のストアを作る。"""
    import boto3

    from message_api.infra.api_client_store import DynamoApiClientStore

    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    return DynamoApiClientStore(table)


def _run(args: argparse.Namespace, store: Any) -> None:
    if args.command == "register":
        token = client_admin.register_client(
            store,
            args.client_id,
            retention_days=args.retention_days,
            rate_limit_per_second=args.rate_limit_per_second,
            daily_job_limit=args.daily_job_limit,
        )
        config = store.get_client(args.client_id)
        print(f"登録しました: client_id={args.client_id}")
        print(f"usage_identifier_key={config.usage_identifier_key}")
        print(f"token={token}")
        print("token は再表示できません。安全な場所に記録してください。")
        print("許可する操作は空です。grant で追加してください。")
    elif args.command == "grant":
        client_admin.grant_operations(store, args.client_id, args.operations)
        print(f"許可しました: {args.client_id}: {' '.join(args.operations)}")
    elif args.command == "revoke-operations":
        client_admin.revoke_operations(store, args.client_id, args.operations)
        print(f"取り消しました: {args.client_id}: {' '.join(args.operations)}")
    elif args.command == "set-limits":
        client_admin.set_limits(
            store,
            args.client_id,
            retention_days=args.retention_days,
            rate_limit_per_second=args.rate_limit_per_second,
            daily_job_limit=args.daily_job_limit,
        )
        print(f"設定しました: {args.client_id}")
    elif args.command == "reissue":
        token = client_admin.reissue_credentials(store, args.client_id)
        print(f"token={token}")
        print("古い認証情報は revoke-token で失効させるまで有効です。")
    elif args.command == "revoke-token":
        client_admin.revoke_credentials(store, args.client_id, args.token)
        print(f"失効させました: {args.client_id}")


def main(argv: Sequence[str] | None = None, *, store: Any = None) -> int:
    """``store`` はテスト用。省略すると環境のテーブルに接続する。"""
    args = build_parser().parse_args(argv)
    try:
        env_config = get_env_config(args.env)
    except ValueError as error:
        print(f"引数の誤り: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        if store is None:
            store = open_store(args.table_name or f"message-api-{env_config.name}", args.region)
        _run(args, store)
    except ValueError as error:
        # 入力の誤り（範囲外の値、未登録の client_id など）。認証情報は含まれない。
        print(f"実行できません: {error}", file=sys.stderr)
        return EXIT_USAGE
    except Exception as error:
        print(f"失敗しました: {type(error).__name__}: {error}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
