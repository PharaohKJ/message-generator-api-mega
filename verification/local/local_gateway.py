#!/usr/bin/env python3
"""SAM CLI と Docker を使わずに、API ハンドラとオーソライザーをローカルの HTTP で動かす（補助）。

``sam local start-api`` の代わりに使える軽い経路。API Gateway の REST API（プロキシ統合、
REQUEST 型 Lambda オーソライザー）の動きを標準ライブラリだけで真似て、同じ Python の
``lambda_handler`` を同じプロセスから呼ぶ。Docker が使えない CI や、素早く試したいときに使う。

真似ている範囲と、真似ていない範囲:

- 真似る: パスのパーセントエンコードを復号して ``path`` に入れる。``/health`` は認証なし。
  それ以外はオーソライザーを呼び、例外なら 401、Deny なら 403、
  Allow ならハンドラを呼ぶ。401 と 403 の本文は、CDK のゲートウェイレスポンスと同じ形にする。
- 真似ない: Usage Plan（429）、リクエスト検証（400、413）、API Gateway のタイムアウト（504）、
  Lambda のコンテナと実行時間制限。これらは SAM Local や実環境で確かめる。

使い方（moto サーバを先に起動し、環境変数を設定しておく。start_local.sh --no-sam が行う）::

    python verification/local/local_gateway.py --port 3000
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

STAGE = "local"
ACCOUNT = "000000000000"
API_ID = "localapi"
REGION = "ap-northeast-1"

# cdk/stacks/gateway_responses.py の GatewayResponse と同じ本文（job_id は null、errors は空）。
# 本物の API Gateway に向けた実行（2026-12-12）で、job_id と errors が無い食い違いが見つかった。
_ERROR_BODIES = {
    401: {
        "error_code": "unauthorized",
        "message": "認証情報を確認できません",
        "retryable": False,
        "job_id": None,
        "errors": [],
    },
    403: {
        "error_code": "forbidden",
        "message": "この操作は許可されていません",
        "retryable": False,
        "job_id": None,
        "errors": [],
    },
}


def default_environment(endpoint: str) -> dict[str, str]:
    """template.yaml と同じ環境変数。moto の接続先とダミーの認証情報を含む。"""
    return {
        "AWS_ENDPOINT_URL": endpoint,
        "AWS_ACCESS_KEY_ID": "dummy",
        "AWS_SECRET_ACCESS_KEY": "dummy",
        "AWS_DEFAULT_REGION": REGION,
        "AWS_REGION": REGION,
        "TABLE_NAME": "message-api-local",
        "MESSAGE_API_ENV": "local",
        "POWERTOOLS_METRICS_NAMESPACE": "MessageApiLocal",
        "POWERTOOLS_SERVICE_NAME": "message-api",
        "LOG_LEVEL": "INFO",
        "MODEL_ID_PARAMETER_NAME": "/message-api/local/model/id",
        "PLATFORMS_PARAMETER_NAME": "/message-api/local/platforms",
        "STYLE_PRESETS_PARAMETER_NAME": "/message-api/local/style-presets",
        "SYNC_TIMEOUT_SECONDS": "25",
        "MESSAGE_API_MODEL_ID": "mock-model",
        "MESSAGE_API_MODEL": "mock",
        "CLIENT_CREDENTIALS_SECRET_ARN": "message-api/local/client-credentials",
    }


def build_event(
    method: str, raw_path: str, headers: dict[str, str], body: str | None
) -> dict[str, Any]:
    """API Gateway（REST、プロキシ統合）のイベントを組み立てる。

    パスは、API Gateway と同じく、パーセントエンコードを復号して ``path`` に入れる
    （Powertools も「API Gateway は URI の非予約文字以外を復号して渡す」前提でルートを照合する）。
    エンコードしたまま渡すと、``DELETE /v1/owners/{owner_id}`` の ``owner_id`` がエンコードした
    文字列のまま届き、クエリの ``owner_id``（復号済み）と別の Owner を指してしまう。
    """
    parts = urlsplit(raw_path)
    query = parse_qs(parts.query, keep_blank_values=True)
    path = unquote(parts.path)
    request_id = str(uuid.uuid4())
    return {
        "resource": path,
        "path": path,
        "httpMethod": method,
        "headers": headers,
        "multiValueHeaders": {k: [v] for k, v in headers.items()},
        "queryStringParameters": {k: v[-1] for k, v in query.items()} or None,
        "multiValueQueryStringParameters": query or None,
        "pathParameters": None,
        "stageVariables": None,
        "body": body,
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "path": f"/{STAGE}{path}",
            "stage": STAGE,
            "requestId": request_id,
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "methodArn": (f"arn:aws:execute-api:{REGION}:{ACCOUNT}:{API_ID}/{STAGE}/{method}{path}"),
    }


def is_denied(policy: dict[str, Any], method_arn: str) -> bool:
    """ポリシーが method_arn を許可していなければ True（Deny が優先。Allow がなければ拒否）。"""
    allowed = False
    for statement in policy.get("Statement", []):
        resources = statement.get("Resource", [])
        resources = [resources] if isinstance(resources, str) else resources
        if not any(fnmatch.fnmatchcase(method_arn, pattern) for pattern in resources):
            continue
        if statement.get("Effect") == "Deny":
            return True
        if statement.get("Effect") == "Allow":
            allowed = True
    return not allowed


def invoke(event: dict[str, Any]) -> dict[str, Any]:
    """オーソライザーとハンドラを API Gateway と同じ順で呼び、プロキシ形式の応答を返す。"""
    from message_api.api import authorizer, handler

    if not (event["httpMethod"] == "GET" and event["path"] == "/health"):
        try:
            auth = authorizer.lambda_handler(event, None)
        except Exception:
            return _gateway_error(401)
        if is_denied(auth["policyDocument"], event["methodArn"]):
            return _gateway_error(403)
        event["requestContext"]["authorizer"] = {
            "principalId": auth["principalId"],
            **auth.get("context", {}),
        }
    return handler.lambda_handler(event, None)


def _gateway_error(status: int) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(_ERROR_BODIES[status], ensure_ascii=False),
    }


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else None
        headers = {k: v for k, v in self.headers.items()}
        response = invoke(build_event(self.command, self.path, headers, body))
        payload = (response.get("body") or "").encode("utf-8")
        self.send_response(int(response["statusCode"]))
        merged: dict[str, str] = dict(response.get("headers") or {})
        for name, values in (response.get("multiValueHeaders") or {}).items():
            merged[name] = ", ".join(values)
        for name, value in merged.items():
            if name.lower() not in ("content-length", "connection"):
                self.send_header(name, str(value))
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = _serve

    def log_message(self, format: str, *args: Any) -> None:
        status = args[1] if len(args) > 1 else ""
        sys.stderr.write(f"[gateway] {self.command} {self.path} -> {status}\n")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3000)
    parser.add_argument(
        "--moto-endpoint",
        default=os.environ.get("MOTO_ENDPOINT", "http://127.0.0.1:5555"),
        help="moto サーバの URL",
    )
    args = parser.parse_args()
    for name, value in default_environment(args.moto_endpoint).items():
        os.environ.setdefault(name, value)
    os.environ.pop("AWS_PROFILE", None)
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    print(f"READY http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
