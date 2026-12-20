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
    python scripts/manage_clients.py --env dev endpoint

``endpoint`` は、利用者に伝える接続先 URL だけを 1 行で表示する（読み取りのみ。末尾の ``/`` なし）。
``register`` と ``reissue`` は、この URL を「利用者に渡す情報」としてトークンと並べて表示する。
URL は CloudFormation スタック ``message-api-<env>-compute`` の出力 ``RestApiEndpoint*`` から取る。

``register`` と ``reissue`` が表示する認証情報（トークン）は、この 1 回しか表示されない。
保存するのは SHA-256 のハッシュだけなので、再表示はできない。
``register`` が表示する流量キー（usage_identifier_key）は、同じ値の API キーを作って
Usage Plan に関連付けるときに使う（cdk/README.md の「API_Client の登録」）。
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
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
# API Gateway の API キーの値は 20 文字以上でなければならない
API_KEY_VALUE_MIN_LENGTH = 20
# compute スタックの出力名の接頭辞（CDK が末尾にハッシュを付ける）
ENDPOINT_OUTPUT_PREFIX = "RestApiEndpoint"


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

    ensure_key = sub.add_parser(
        "ensure-api-key",
        help="流量キーと同じ値の API キーを作り、Usage Plan に関連付ける（冪等。値は表示しない）",
    )
    ensure_key.add_argument("--client-id", required=True)
    sub.add_parser(
        "endpoint",
        help="利用者に伝える接続先 URL だけを 1 行で表示する（読み取りのみ。トークンは出さない）",
    )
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


def open_apigateway(region: str) -> Any:
    """API Gateway のクライアントを作る。スロットリングに備えて再試行を増やす。"""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "apigateway",
        region_name=region,
        config=Config(retries={"mode": "standard", "max_attempts": 8}),
    )


def open_cloudformation(region: str) -> Any:
    """CloudFormation のクライアントを作る。"""
    import boto3

    return boto3.client("cloudformation", region_name=region)


def get_endpoint_url(cfn: Any, env_name: str) -> str:
    """compute スタックの出力から接続先 URL を取り出す（末尾の / は除く）。

    取れなければ ValueError（スタックが無い、権限が無い、出力が無いなど）。
    """
    stack_name = f"message-api-{env_name}-compute"
    try:
        stacks = cfn.describe_stacks(StackName=stack_name)["Stacks"]
    except Exception as error:
        code = _error_code(error) or type(error).__name__
        raise ValueError(f"スタック {stack_name} を読めません（{code}）") from error
    for output in stacks[0].get("Outputs", []) if stacks else []:
        if str(output.get("OutputKey", "")).startswith(ENDPOINT_OUTPUT_PREFIX):
            return str(output["OutputValue"]).rstrip("/")
    raise ValueError(f"スタック {stack_name} に出力 {ENDPOINT_OUTPUT_PREFIX} がありません")


def _lookup_endpoint_for_handout(cfn: Any, env_name: str) -> str | None:
    """register と reissue 用。取れなければ案内を出して None を返し、処理は続ける。"""
    try:
        return get_endpoint_url(cfn, env_name)
    except Exception as error:
        print(
            f"接続先 URL を取得できませんでした（{error}）。"
            f"manage_clients.py --env {env_name} endpoint で確認してください",
            file=sys.stderr,
        )
        return None


def _print_handout(endpoint_url: str | None, token: str) -> None:
    """利用者に渡す情報を 1 つのまとまりで表示する。トークンはここにだけ出る。"""
    print("--- 利用者に渡す情報 ---")
    if endpoint_url is not None:
        print(f"endpoint_url: {endpoint_url}")
    print(f"token={token}")
    print("token は再表示できません。安全な場所に記録してください。")


def _error_code(error: Exception) -> str:
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        return str(response.get("Error", {}).get("Code", ""))
    return ""


def find_usage_plan_id(apigw: Any, plan_name: str) -> str:
    """Usage Plan を名前（完全一致）で探して ID を返す。無ければ、複数あれば ValueError。"""
    matches = [
        plan["id"]
        for page in apigw.get_paginator("get_usage_plans").paginate()
        for plan in page.get("items", [])
        if plan.get("name") == plan_name
    ]
    if not matches:
        raise ValueError(
            f"Usage Plan {plan_name} が見つかりません。"
            "先に cdk deploy で compute スタックをデプロイしてください"
        )
    if len(matches) > 1:
        raise ValueError(f"Usage Plan {plan_name} が {len(matches)} 件あります。1 件にしてください")
    return str(matches[0])


def _find_api_key_by_value(apigw: Any, value: str) -> dict[str, Any] | None:
    for page in apigw.get_paginator("get_api_keys").paginate(includeValues=True):
        for key in page.get("items", []):
            if key.get("value") == value:
                return dict(key)
    return None


@dataclass(frozen=True)
class ApiKeyResult:
    """API キーの確認結果。値は持たない。"""

    created: bool  # API キーを新しく作った
    associated: bool  # 既定の Usage Plan に新しく関連付けた
    key_name: str
    disabled: bool = False  # 同じ値のキーがあるが無効になっている（変更しない）


def ensure_api_key(
    apigw: Any,
    env_name: str,
    client_id: str,
    usage_identifier_key: str,
    *,
    plan_id: str | None = None,
) -> ApiKeyResult:
    """流量キーと同じ値の API キーを作り、既定の Usage Plan に関連付ける（冪等）。

    - 同じ値の API キーが既にあれば、作らない（CDK が EnvConfig.api_clients から作った
      API_Client 用のキーも、名前にかかわらずここで見つかる）。
    - そのキーがどの Usage Plan にも関連付いていないときだけ、既定の Usage Plan に関連付ける。
      API_Client 用の Usage Plan に入っているキーを、既定の Usage Plan にも入れることはしない。
    """
    if len(usage_identifier_key) < API_KEY_VALUE_MIN_LENGTH:
        raise ValueError(
            f"流量キーが短すぎます（API キーの値は {API_KEY_VALUE_MIN_LENGTH} 文字以上が必要）"
        )
    plan_name = f"message-api-{env_name}"
    key_name = f"{plan_name}-{client_id}"
    if plan_id is None:
        plan_id = find_usage_plan_id(apigw, plan_name)
    key = _find_api_key_by_value(apigw, usage_identifier_key)
    created = False
    if key is None:
        try:
            key = apigw.create_api_key(name=key_name, value=usage_identifier_key, enabled=True)
            created = True
        except Exception as error:
            if _error_code(error) != "ConflictException":
                raise
            # 同時に作られた場合。もう一度探し、無ければ失敗として扱う
            key = _find_api_key_by_value(apigw, usage_identifier_key)
            if key is None:
                raise
    key_id = key["id"]
    plans = [
        plan["id"]
        for page in apigw.get_paginator("get_usage_plans").paginate(keyId=key_id)
        for plan in page.get("items", [])
    ]
    associated = False
    if not plans:
        apigw.create_usage_plan_key(usagePlanId=plan_id, keyId=key_id, keyType="API_KEY")
        associated = True
    return ApiKeyResult(
        created=created,
        associated=associated,
        key_name=str(key.get("name", key_name)),
        disabled=not created and not key.get("enabled", True),
    )


def _report_api_key(result: ApiKeyResult, env_name: str) -> None:
    if result.created:
        print(f"API キーを作りました: name={result.key_name}")
    elif result.associated:
        print(f"既存の API キーを Usage Plan message-api-{env_name} に関連付けました")
    else:
        print("API キーは既にあります。変更しませんでした")
    if result.associated and result.created:
        print(f"Usage Plan message-api-{env_name} に関連付けました")
    if result.disabled:
        print(
            "警告: 同じ値の API キーが無効になっています。有効にしないと全操作が 403 になります",
            file=sys.stderr,
        )


def _run(args: argparse.Namespace, store: Any, apigw: Any = None, cfn: Any = None) -> int:
    if args.command == "endpoint":
        try:
            print(get_endpoint_url(cfn, args.env))
        except ValueError as error:
            raise ValueError(f"接続先 URL を取得できませんでした: {error}") from error
        return EXIT_OK
    if args.command == "register":
        # Usage Plan が無いと API キーを関連付けられない。登録の前に確かめ、
        # 無ければ何も登録せずに終わる（トークンを出さずに失敗させる）。
        plan_id = find_usage_plan_id(apigw, f"message-api-{args.env}")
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
        print("許可する操作は空です。grant で追加してください。")
        result = None
        failure: Exception | None = None
        try:
            result = ensure_api_key(
                apigw, args.env, args.client_id, config.usage_identifier_key, plan_id=plan_id
            )
        except Exception as error:
            failure = error
        if result is not None:
            _report_api_key(result, args.env)
        _print_handout(_lookup_endpoint_for_handout(cfn, args.env), token)
        if failure is not None:
            # 登録とトークンは済んでいる。API キーだけ、後から ensure-api-key で作れる。
            print(
                f"API キーの作成に失敗しました: {type(failure).__name__}。"
                f"登録は済んでいます。原因を直してから ensure-api-key --client-id "
                f"{args.client_id} を実行してください",
                file=sys.stderr,
            )
            return EXIT_FAILED
    elif args.command == "ensure-api-key":
        config = store.get_client(args.client_id)
        if config is None:
            raise ValueError(f"未登録の client_id です: {args.client_id}")
        _report_api_key(
            ensure_api_key(apigw, args.env, args.client_id, config.usage_identifier_key),
            args.env,
        )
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
        _print_handout(_lookup_endpoint_for_handout(cfn, args.env), token)
        print("古い認証情報は revoke-token で失効させるまで有効です。")
    elif args.command == "revoke-token":
        client_admin.revoke_credentials(store, args.client_id, args.token)
        print(f"失効させました: {args.client_id}")
    return EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    store: Any = None,
    apigw: Any = None,
    cfn: Any = None,
) -> int:
    """``store``、``apigw``、``cfn`` はテスト用。省略すると環境のテーブルなどに接続する。"""
    args = build_parser().parse_args(argv)
    try:
        env_config = get_env_config(args.env)
    except ValueError as error:
        print(f"引数の誤り: {error}", file=sys.stderr)
        return EXIT_USAGE
    try:
        if cfn is None and args.command in ("register", "reissue", "endpoint"):
            cfn = open_cloudformation(args.region)
        if store is None and args.command != "endpoint":
            store = open_store(args.table_name or f"message-api-{env_config.name}", args.region)
        if apigw is None and args.command in ("register", "ensure-api-key"):
            apigw = open_apigateway(args.region)
        return _run(args, store, apigw, cfn)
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
