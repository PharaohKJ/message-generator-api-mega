"""冪等性の純粋な判定（要件 15）。AWS には依存しない。

リクエストの指紋（操作の種類と本文の正規化ハッシュ）の計算、Idempotency_Key の検証、
既存の記録と再送の突き合わせを行う。記録の読み書きは infra/idempotency_store.py が担う。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

# Idempotency_Key の保持期間（要件 15.2）。最初の受信から 24 時間。
RETENTION = timedelta(hours=24)

# Idempotency_Key の長さの範囲（要件 15.1）。文字数（コードポイント）で数える。
KEY_MIN_LENGTH = 1
KEY_MAX_LENGTH = 255

# 指紋から除く、本文中の Idempotency_Key の項目名
_KEY_FIELD = "idempotency_key"

# 記録の状態。pending は、Generation_Job をまだ紐付けていない登録直後の状態
STATUS_PENDING = "pending"
STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"


class IdemOutcome(StrEnum):
    """再送の判定結果の区分。"""

    PROCEED = "proceed"  # 新しい Job_ID を発行して処理を続ける
    REPLAY_SUCCEEDED = "replay_succeeded"  # 既存の Result_Envelope を HTTP 200 で返す
    REPLAY_FAILED = "replay_failed"  # 最初と同じエラー応答を返す
    IN_PROGRESS = "in_progress"  # HTTP 202 で Job_ID と現在の状態を返す
    CONFLICT = "conflict"  # 409 idempotency_key_conflict（retryable=false）
    DELETED = "deleted"  # 404（Owner 単位の削除の対象）


@dataclass(frozen=True)
class IdemDecision:
    """判定の結果。区分に応じて、応答の組み立てに必要な値を持つ。"""

    outcome: IdemOutcome
    job_id: str | None = None
    status: str | None = None
    http_status: int | None = None
    error_code: str | None = None
    retryable: bool | None = None


@dataclass(frozen=True)
class IdemRecord:
    """保持している冪等性の記録（DynamoDB の項目を読んだ形）。"""

    operation: str
    request_hash: str
    received_at: datetime
    status: str
    job_id: str | None = None
    http_status: int | None = None
    error_code: str | None = None
    retryable: bool | None = None


def validate_idempotency_key(key: object) -> str:
    """Idempotency_Key を検証して返す。1〜255 文字の文字列でなければ ValueError。"""
    if not isinstance(key, str):
        raise ValueError("Idempotency_Key は文字列にしてください")
    if not KEY_MIN_LENGTH <= len(key) <= KEY_MAX_LENGTH:
        raise ValueError(
            f"Idempotency_Key は {KEY_MIN_LENGTH} 文字以上 {KEY_MAX_LENGTH} 文字以下にしてください"
        )
    return key


def request_fingerprint(operation: str, body: Mapping[str, Any]) -> str:
    """操作の種類とリクエスト本文の指紋（SHA-256 の 16 進文字列）を返す。

    キーをソートした JSON にするので、項目の並び順の違いは影響しない。
    JSON の区切りの空白は含めない（文字列の値の内部の空白は変えない）。
    本文中の Idempotency_Key は同じキーで比べるため、指紋から除く。
    """
    payload = {k: v for k, v in body.items() if k != _KEY_FIELD}
    canonical = json.dumps(
        {"operation": str(operation), "body": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def is_expired(received_at: datetime, now: datetime) -> bool:
    """保持期間（最初の受信から 24 時間）を過ぎているか。"""
    return now >= received_at + RETENTION


def decide(
    record: IdemRecord | None,
    operation: str,
    request_hash: str,
    now: datetime,
    is_job_deleted: Callable[[str], bool],
) -> IdemDecision:
    """既存の記録と今回のリクエストを突き合わせて判定する（要件 15.3〜15.7、15.10、15.11）。

    記録がない、または保持期間を過ぎていれば PROCEED（初めての依頼として扱う）。
    retryable=true の failed も PROCEED（新しい試行）。この場合の記録の付け替えは
    呼び出し側（ストア）が原子的に行う。
    """
    if record is None or is_expired(record.received_at, now):
        return IdemDecision(IdemOutcome.PROCEED)
    if record.operation != operation or record.request_hash != request_hash:
        return IdemDecision(IdemOutcome.CONFLICT)
    # Job をまだ紐付けていない同時到着の相手は、処理中として扱う
    if record.job_id is None or record.status == STATUS_PENDING:
        return IdemDecision(IdemOutcome.IN_PROGRESS, status=STATUS_QUEUED)
    if record.status == STATUS_FAILED and record.retryable:
        return IdemDecision(IdemOutcome.PROCEED, job_id=record.job_id)
    if is_job_deleted(record.job_id):
        return IdemDecision(IdemOutcome.DELETED, job_id=record.job_id)
    if record.status == STATUS_SUCCEEDED:
        return IdemDecision(
            IdemOutcome.REPLAY_SUCCEEDED, job_id=record.job_id, status=record.status
        )
    if record.status == STATUS_FAILED:
        return IdemDecision(
            IdemOutcome.REPLAY_FAILED,
            job_id=record.job_id,
            status=record.status,
            http_status=record.http_status,
            error_code=record.error_code,
            retryable=False,
        )
    return IdemDecision(IdemOutcome.IN_PROGRESS, job_id=record.job_id, status=record.status)
