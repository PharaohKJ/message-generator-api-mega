"""API ハンドラの Lambda エントリ（``message_api.api.handler.lambda_handler``）。

初期化（コールドスタートの 1 回）で、環境変数から依存を組み立てる。

必要な環境変数（CDK の ``compute_stack`` が渡す）:
    TABLE_NAME、MESSAGE_API_ENV、MODEL_ID_PARAMETER_NAME、PLATFORMS_PARAMETER_NAME、
    STYLE_PRESETS_PARAMETER_NAME、SYNC_TIMEOUT_SECONDS、MESSAGE_API_MODEL_ID、
    MESSAGE_API_MODEL（任意。``mock`` で Mock_Model）、CLIENT_CREDENTIALS_SECRET_ARN。

起動時に読み込めなかった項目（SSM、Secrets Manager、モデルの設定、Sync_Timeout の値）は、
ヘルスチェックを 503 にし、それ以外の操作を 503（service_unavailable）で止める（要件 24.6）。
項目の名前だけをログに出し、値は出さない。

検索カーソルの署名鍵は、Secrets Manager のシークレット（``CLIENT_CREDENTIALS_SECRET_ARN``）の値から
HMAC で導出する。API ハンドラが読める秘密がこの 1 つだけなので、これを元にする。
シークレットを差し替えると、発行済みのカーソルは無効になる。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools.event_handler import APIGatewayRestResolver

from message_api.api.app import create_app
from message_api.api.bootstrap import (
    ENV_CLIENT_CREDENTIALS_SECRET,
    Bootstrap,
    bootstrap,
)
from message_api.api.usecase_dispatcher import UseCaseDispatcher
from message_api.app.job_creation import (
    GenerationJobService,
    JobServiceConfig,
    parse_sync_timeout,
)
from message_api.app.model_ports import GenerationModel, ModelOutput, ModelUnavailableError, Prompt
from message_api.infra.health_probe import (
    DynamoHealthProbe,
    StartupStatus,
    build_probe_config,
)
from message_api.infra.idempotency_store import DynamoIdempotencyStore
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.model_factory import build_generation_model
from message_api.infra.project_repository import DynamoProjectRepository
from message_api.infra.quota_store import DynamoQuotaStore
from message_api.infra.ssm_catalog import SsmCatalogSource
from message_api.observability import configure_logging

logger = logging.getLogger(__name__)

ENV_TABLE_NAME = "TABLE_NAME"
ENV_SYNC_TIMEOUT = "SYNC_TIMEOUT_SECONDS"

# 起動時に失敗した項目としてログと StartupStatus に出す名前
ITEM_MODEL = "model"
ITEM_SYNC_TIMEOUT = "sync_timeout"

_CURSOR_KEY_LABEL = b"message-api/candidate-cursor/v1"


class _UnavailableModel:
    """モデルの設定を読めなかったときの代わり。呼ばれても一時的な障害として扱う。"""

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        raise ModelUnavailableError()


def derive_cursor_key(secrets_client: Any, secret_id: str) -> bytes | None:
    """シークレットの値から、検索カーソルの署名鍵を導出する。読めなければ None。"""
    try:
        response = secrets_client.get_secret_value(SecretId=secret_id)
        value = response.get("SecretString")
        material = value.encode("utf-8") if value is not None else response["SecretBinary"]
    except Exception:
        logger.error("カーソルの署名鍵の元になるシークレットを読めなかった")
        return None
    return hmac.new(bytes(material), _CURSOR_KEY_LABEL, hashlib.sha256).digest()


def build_dispatcher(
    environ: Mapping[str, str],
    *,
    ssm_client: Any,
    secrets_client: Any,
    dynamodb: Any,
    probe_dynamodb: Any | None = None,
    model: GenerationModel | None = None,
) -> UseCaseDispatcher:
    """環境変数と AWS クライアントから Dispatcher を組み立てる。

    Args:
        environ: 環境変数。
        ssm_client: SSM のクライアント。
        secrets_client: Secrets Manager のクライアント。
        dynamodb: DynamoDB の ServiceResource。
        probe_dynamodb: ヘルスチェック用の ServiceResource（短いタイムアウト）。省略時は dynamodb。
        model: 生成モデル。省略時は環境変数から作る（テストで差し替える）。
    """
    boot = bootstrap(environ, ssm_client, secrets_client)
    failed: list[str] = []

    if model is None:
        try:
            model = build_generation_model(environ)
        except ValueError:
            logger.error("起動時に必要な項目を読み込めなかった: %s", ITEM_MODEL)
            failed.append(ITEM_MODEL)
            model = _UnavailableModel()

    try:
        sync_timeout = parse_sync_timeout(environ.get(ENV_SYNC_TIMEOUT))
    except ValueError:
        logger.error("起動時に必要な項目を読み込めなかった: %s", ITEM_SYNC_TIMEOUT)
        failed.append(ITEM_SYNC_TIMEOUT)
        sync_timeout = JobServiceConfig().sync_timeout_seconds

    if failed:
        boot = Bootstrap(
            status=StartupStatus(
                failed_names=boot.startup_errors + tuple(failed),
                recorded_at=boot.status.recorded_at,
            )
        )

    table = dynamodb.Table(environ[ENV_TABLE_NAME])
    probe_table = (dynamodb if probe_dynamodb is None else probe_dynamodb).Table(
        environ[ENV_TABLE_NAME]
    )
    cursor_key = derive_cursor_key(secrets_client, environ.get(ENV_CLIENT_CREDENTIALS_SECRET, ""))

    repo = DynamoJobRepository(table, cursor_secret=cursor_key)
    project_repo = DynamoProjectRepository(table, cursor_secret=cursor_key)
    catalog_source = SsmCatalogSource.from_env(ssm_client, environ=dict(environ))
    service = GenerationJobService(
        repo,
        project_repo,
        catalog_source,
        model,
        DynamoIdempotencyStore(table),
        DynamoQuotaStore(table),
        config=JobServiceConfig(sync_timeout_seconds=sync_timeout),
        clock=lambda: datetime.now(UTC),
    )
    return UseCaseDispatcher(
        repo=repo,
        project_repo=project_repo,
        catalog_source=catalog_source,
        job_service=service,
        health_probe=DynamoHealthProbe(probe_table),
        boot=boot,
    )


_app: APIGatewayRestResolver | None = None


def _get_app() -> APIGatewayRestResolver:
    """リゾルバーを遅延初期化する（モジュールの読み込み時に AWS へ接続しない）。"""
    global _app
    if _app is None:
        import boto3

        configure_logging()
        dispatcher = build_dispatcher(
            os.environ,
            ssm_client=boto3.client("ssm"),
            secrets_client=boto3.client("secretsmanager"),
            dynamodb=boto3.resource("dynamodb"),
            probe_dynamodb=boto3.resource("dynamodb", config=build_probe_config()),
        )
        _app = create_app(dispatcher)
    return _app


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Lambda のエントリーポイント。"""
    result: dict[str, Any] = _get_app().resolve(event, context)
    return result
