#!/usr/bin/env python3
"""moto サーバを起動し、Mock_Model 用の初期データを投入する（要件 26.5、26.9、26.10）。

外部のネットワークと AWS の認証情報なしで Message_API を動かすための補助。次を行う。

1. moto のサーバ（DynamoDB、SSM、Secrets Manager の偽実装）をローカルで起動する。
2. CDK と同じ定義のテーブル（PK/SK、GSI1、GSI2、ttl）を作る。
3. SSM のパラメータ（モデル識別子、Platform_Profile、Style_Preset）を入れる。
   Platform と Style_Preset の中身は ``cdk/settings_data.py`` を読むので、設定データと一致する。
4. Secrets Manager のシークレット（カーソル署名鍵の元）を入れる。
5. Test_Scenario 用の API_Client を 3 件登録する（TOKEN、TOKEN_NO_PERMISSION、TOKEN_OTHER）。

使い方::

    python verification/local/moto_server.py [--host 127.0.0.1] [--port 5555]

起動してシードを終えると ``READY`` を標準出力に出し、Ctrl+C まで待つ。
``--seed-only`` は、すでに動いているサーバ（``--endpoint``）にシードだけを行う。
AWS の認証情報は不要で、ダミーの値を環境変数に設定する。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
SETTINGS_DATA = ROOT / "cdk" / "settings_data.py"

REGION = "ap-northeast-1"
ENV_NAME = "local"
TABLE_NAME = f"message-api-{ENV_NAME}"
MODEL_ID_PARAMETER = f"/message-api/{ENV_NAME}/model/id"
PLATFORMS_PARAMETER = f"/message-api/{ENV_NAME}/platforms"
STYLE_PRESETS_PARAMETER = f"/message-api/{ENV_NAME}/style-presets"
CLIENT_CREDENTIALS_SECRET = f"message-api/{ENV_NAME}/client-credentials"

# Test_Scenario が使うトークン（ローカル専用のダミー値。環境変数で変えられる）
TOKEN_VARS: dict[str, tuple[str, str, bool]] = {
    # 環境変数名: (既定のトークン, API_Client の ID, すべての操作を許可するか)
    "TOKEN": ("local-token-main", "local-client-main", True),
    "TOKEN_NO_PERMISSION": ("local-token-noperm", "local-client-noperm", False),
    "TOKEN_OTHER": ("local-token-other", "local-client-other", True),
}


def set_dummy_credentials() -> None:
    """AWS の認証情報の代わりにダミー値を設定する（実環境の認証情報を使わせない）。"""
    for name in ("AWS_PROFILE", "AWS_SESSION_TOKEN"):
        os.environ.pop(name, None)
    os.environ["AWS_ACCESS_KEY_ID"] = "dummy"
    os.environ["AWS_SECRET_ACCESS_KEY"] = "dummy"
    os.environ["AWS_DEFAULT_REGION"] = REGION
    os.environ["AWS_REGION"] = REGION


def token_values() -> dict[str, str]:
    """各環境変数に使うトークンの値（環境変数に指定があればそれを使う）。"""
    return {name: os.environ.get(name) or default for name, (default, _, _) in TOKEN_VARS.items()}


def _load_settings_data() -> Any:
    spec = importlib.util.spec_from_file_location("message_api_cdk_settings_data", SETTINGS_DATA)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def seed(endpoint: str) -> dict[str, str]:
    """moto サーバ（``endpoint``）にテーブル、パラメータ、シークレット、API_Client を入れる。"""
    import boto3

    sys.path.insert(0, str(SRC))
    from message_api.domain.api_client import ALL_OPERATIONS, ApiClientConfig, hash_token
    from message_api.infra.api_client_store import DynamoApiClientStore

    settings = _load_settings_data()
    kwargs: dict[str, Any] = {"endpoint_url": endpoint, "region_name": REGION}

    dynamodb = boto3.resource("dynamodb", **kwargs)
    table = dynamodb.create_table(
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
    table.wait_until_exists()
    dynamodb.meta.client.update_time_to_live(
        TableName=TABLE_NAME, TimeToLiveSpecification={"Enabled": True, "AttributeName": "ttl"}
    )

    ssm = boto3.client("ssm", **kwargs)
    for name, value in (
        (MODEL_ID_PARAMETER, "mock-model"),
        (PLATFORMS_PARAMETER, settings.platforms_json()),
        (STYLE_PRESETS_PARAMETER, settings.style_presets_json()),
    ):
        ssm.put_parameter(Name=name, Value=value, Type="String", Overwrite=True)

    secrets = boto3.client("secretsmanager", **kwargs)
    secrets.create_secret(Name=CLIENT_CREDENTIALS_SECRET, SecretString="{}")

    store = DynamoApiClientStore(table)
    tokens = token_values()
    for name, (_, client_id, allow_all) in TOKEN_VARS.items():
        store.put_client(
            ApiClientConfig(
                client_id=client_id,
                allowed_operations=frozenset(ALL_OPERATIONS if allow_all else ()),
                usage_identifier_key=hashlib.sha256(client_id.encode()).hexdigest()[:20],
            )
        )
        store.add_token(client_id, hash_token(tokens[name]))
    return tokens


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5555)
    parser.add_argument("--seed-only", action="store_true", help="サーバを起動せず、シードだけ行う")
    parser.add_argument("--endpoint", help="--seed-only の接続先（既定は http://host:port）")
    args = parser.parse_args()

    set_dummy_credentials()
    host = "127.0.0.1" if args.host == "0.0.0.0" else args.host
    endpoint = args.endpoint or f"http://{host}:{args.port}"

    if args.seed_only:
        seed(endpoint)
        print("SEEDED")
        return 0

    from moto.server import ThreadedMotoServer

    server = ThreadedMotoServer(ip_address=args.host, port=args.port, verbose=False)
    server.start()
    try:
        seed(endpoint)
        print(f"READY {endpoint}", flush=True)
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
    finally:
        server.stop()


if __name__ == "__main__":
    sys.exit(main())
