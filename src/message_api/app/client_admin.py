"""運用者向けの API_Client 管理操作（要件 1.3、1.8、1.10、21.8、22.1、22.2）。

公開 API ではなく、運用者がコマンドラインや管理用スクリプトから呼ぶ関数。
ストアは ``AdminStore`` のインターフェースだけに依存し、AWS には依存しない
（実体は ``DynamoApiClientStore``）。
認証情報（トークン）の平文は保存もログ出力もしない。登録と再発行の戻り値として一度だけ返す。
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from dataclasses import replace
from typing import Protocol

from message_api.domain.api_client import (
    ALL_OPERATIONS,
    DEFAULT_DAILY_JOB_LIMIT,
    DEFAULT_RATE_LIMIT_PER_SECOND,
    DEFAULT_RETENTION_DAYS,
    ApiClientConfig,
    hash_token,
)

# DynamoDB のキー（``CLIENT#<client_id>``）に使えない文字（``#`` など）を避ける
_CLIENT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_TOKEN_BYTES = 32


class AdminStore(Protocol):
    """管理操作が使うストアの最小のインターフェース。"""

    def get_client(self, client_id: str) -> ApiClientConfig | None: ...

    def put_client(self, config: ApiClientConfig) -> None: ...

    def add_token(self, client_id: str, token_hash: str) -> None: ...

    def revoke_token(self, client_id: str, token_hash: str) -> None: ...


def generate_token() -> str:
    """暗号論的に安全な乱数で認証情報（トークン）を生成する。"""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def _validate_client_id(client_id: str) -> None:
    if not isinstance(client_id, str) or not _CLIENT_ID_PATTERN.match(client_id):
        raise ValueError("client_id は英数字、ハイフン、アンダースコアの 1〜64 文字にしてください")


def _validate_operations(operations: Iterable[str]) -> frozenset[str]:
    requested = frozenset(operations)
    unknown = requested - ALL_OPERATIONS
    if unknown:
        raise ValueError(f"未知の操作です: {sorted(unknown)}")
    return requested


def _require_client(store: AdminStore, client_id: str) -> ApiClientConfig:
    client = store.get_client(client_id)
    if client is None:
        raise ValueError(f"API_Client が登録されていません: {client_id}")
    return client


def register_client(
    store: AdminStore,
    client_id: str,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    rate_limit_per_second: int = DEFAULT_RATE_LIMIT_PER_SECOND,
    daily_job_limit: int = DEFAULT_DAILY_JOB_LIMIT,
    usage_identifier_key: str | None = None,
) -> str:
    """API_Client を新規登録し、最初の認証情報（トークン）を返す。

    許可する操作は空で作る（要件 1.10）。トークンの平文は戻り値としてだけ返し、
    保存するのは SHA-256 のハッシュだけ。client_id が登録済みなら ``ValueError``。
    """
    _validate_client_id(client_id)
    if store.get_client(client_id) is not None:
        raise ValueError(f"API_Client は登録済みです: {client_id}")
    config = ApiClientConfig(
        client_id=client_id,
        allowed_operations=frozenset(),
        retention_days=retention_days,
        rate_limit_per_second=rate_limit_per_second,
        daily_job_limit=daily_job_limit,
        usage_identifier_key=usage_identifier_key or secrets.token_urlsafe(24),
    )
    store.put_client(config)
    token = generate_token()
    store.add_token(client_id, hash_token(token))
    return token


def grant_operations(store: AdminStore, client_id: str, operations: Iterable[str]) -> None:
    """指定した操作の呼び出しを許可する（要件 1.3）。未知の操作名は ``ValueError``。"""
    requested = _validate_operations(operations)
    client = _require_client(store, client_id)
    store.put_client(replace(client, allowed_operations=client.allowed_operations | requested))


def revoke_operations(store: AdminStore, client_id: str, operations: Iterable[str]) -> None:
    """指定した操作の許可を取り消す（要件 1.3）。未知の操作名は ``ValueError``。"""
    requested = _validate_operations(operations)
    client = _require_client(store, client_id)
    store.put_client(replace(client, allowed_operations=client.allowed_operations - requested))


def reissue_credentials(store: AdminStore, client_id: str) -> str:
    """新しい認証情報を発行して返す（要件 1.8）。

    古い認証情報は ``revoke_credentials`` で失効させるまで有効なまま残る。
    """
    _require_client(store, client_id)
    token = generate_token()
    store.add_token(client_id, hash_token(token))
    return token


def revoke_credentials(store: AdminStore, client_id: str, token_or_hash: str) -> None:
    """認証情報を失効させる（要件 1.8、1.9）。

    ``token_or_hash`` にはトークン本体か、その SHA-256（16 進 64 文字）を渡す。
    その API_Client に存在しない認証情報なら ``ValueError``。
    """
    client = _require_client(store, client_id)
    token_hash = (
        token_or_hash if _SHA256_HEX_PATTERN.match(token_or_hash) else hash_token(token_or_hash)
    )
    if token_hash not in client.token_hashes:
        raise ValueError("指定した認証情報は存在しません")
    store.revoke_token(client_id, token_hash)


def set_limits(
    store: AdminStore,
    client_id: str,
    *,
    retention_days: int | None = None,
    rate_limit_per_second: int | None = None,
    daily_job_limit: int | None = None,
) -> None:
    """保持期間と流量の上限を設定する（要件 21.8、22.1、22.2）。

    指定した項目だけを更新する。範囲外の値は ``ValueError`` で拒否し、それまでの値を保つ。
    範囲は保持期間 1〜3,650 日、1 秒あたり 1〜1,000、1 日あたり 1〜1,000,000。
    """
    client = _require_client(store, client_id)
    # ApiClientConfig の検証で範囲外を拒否する（保存の前に失敗するので、既存の値は変わらない）
    updated = replace(
        client,
        retention_days=client.retention_days if retention_days is None else retention_days,
        rate_limit_per_second=(
            client.rate_limit_per_second if rate_limit_per_second is None else rate_limit_per_second
        ),
        daily_job_limit=client.daily_job_limit if daily_job_limit is None else daily_job_limit,
    )
    store.put_client(updated)


__all__ = [
    "AdminStore",
    "generate_token",
    "grant_operations",
    "register_client",
    "reissue_credentials",
    "revoke_credentials",
    "revoke_operations",
    "set_limits",
]
