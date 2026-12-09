"""Generation_Job の状態機械と ID の発行。

状態は queued→processing→succeeded／failed の順に進み、queued→failed も許す
（要件 2.3、2.4）。succeeded と failed は終端で、そこからの遷移は一切ない。
この性質により次の要件を満たす。

- 要件 16.5: Sync_Timeout を過ぎた同期の Generation_Job は、queued でも processing でも
  failed にできる（どちらも許可された遷移）ので、特別な処理は要らない。
- 要件 16.7: タイムアウトで failed にした後に生成の処理が終わっても、failed からの遷移を
  許さないので状態は戻らない（``transition`` が InvalidTransitionError を送出する）。
"""

from __future__ import annotations

import secrets
import time
from dataclasses import replace
from datetime import datetime

from message_api.domain.enums import (
    DeliveryMode,
    GenerationMode,
    JobStatus,
    MessageType,
    ProofreadLevel,
    can_transition,
)
from message_api.domain.job_metadata import validate_correlation_id, validate_parent_job_id
from message_api.domain.models import (
    ErrorBody,
    GenerationJob,
    JobInput,
    ReferenceMessage,
    StyleParameters,
)

# ULID の文字集合（Crockford の base32）。
_ULID_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

JOB_ID_PREFIX = "job_"
CANDIDATE_ID_PREFIX = "cand_"


class InvalidTransitionError(ValueError):
    """許されない状態遷移を行おうとしたときの例外。"""

    def __init__(self, from_status: JobStatus, to_status: JobStatus) -> None:
        super().__init__(f"状態 {from_status.value} から {to_status.value} への遷移は許されません")
        self.from_status = from_status
        self.to_status = to_status


def _new_ulid() -> str:
    """ULID 風の 26 文字を返す（先頭 10 文字がミリ秒の時刻、残り 16 文字が乱数）。

    時刻順に並び、同じミリ秒でも 80 ビットの乱数で衝突しない。
    """
    millis = time.time_ns() // 1_000_000
    value = (millis << 80) | secrets.randbits(80)
    chars = []
    for _ in range(26):
        chars.append(_ULID_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_job_id() -> str:
    """一意な Job_ID を発行する（要件 2.1）。"""
    return JOB_ID_PREFIX + _new_ulid()


def new_candidate_id() -> str:
    """Message_API 全体で一意な Candidate_ID を発行する。"""
    return CANDIDATE_ID_PREFIX + _new_ulid()


def create_job(
    *,
    api_client_id: str,
    owner_id: str,
    message_type: MessageType,
    generation_mode: GenerationMode,
    platform: str,
    job_input: JobInput,
    style_parameters: StyleParameters,
    now: datetime,
    delivery_mode: DeliveryMode = DeliveryMode.SYNC,
    proofread_level: ProofreadLevel | None = None,
    reference_messages: tuple[ReferenceMessage, ...] = (),
    parent_job_id: str | None = None,
    correlation_id: str | None = None,
    job_id: str | None = None,
) -> GenerationJob:
    """新しい Generation_Job を queued で作る（要件 2.4）。

    ``job_id`` を省略すると新しい Job_ID を発行する。``now`` は作成日時と更新日時になる。
    Correlation_ID は 1〜128 文字（要件 2.8）、親 Job_ID は空文字不可（要件 10.2）で、
    範囲外は ValueError にする。
    """
    correlation_id = validate_correlation_id(correlation_id)
    parent_job_id = validate_parent_job_id(parent_job_id)
    return GenerationJob(
        job_id=new_job_id() if job_id is None else job_id,
        api_client_id=api_client_id,
        owner_id=owner_id,
        status=JobStatus.QUEUED,
        message_type=message_type,
        generation_mode=generation_mode,
        platform=platform,
        input=job_input,
        style_parameters=style_parameters,
        created_at=now,
        updated_at=now,
        delivery_mode=delivery_mode,
        proofread_level=proofread_level,
        reference_messages=reference_messages,
        parent_job_id=parent_job_id,
        correlation_id=correlation_id,
    )


def transition(
    job: GenerationJob,
    to: JobStatus,
    *,
    now: datetime,
    error: ErrorBody | None = None,
) -> GenerationJob:
    """状態を ``to`` に進めた新しい Generation_Job を返す。元のオブジェクトは変えない。

    許される遷移は queued→processing、queued→failed、processing→succeeded、
    processing→failed の 4 通りだけで、それ以外は InvalidTransitionError にする。
    failed への遷移ではエラーが必須で、failed 以外ではエラーを持たせない。
    更新日時は ``now`` にする。
    """
    if not can_transition(job.status, to):
        raise InvalidTransitionError(job.status, to)
    if to is JobStatus.FAILED and error is None:
        raise ValueError("failed への遷移にはエラーが必要です")
    if to is not JobStatus.FAILED and error is not None:
        raise ValueError("failed 以外への遷移にエラーは持たせられません")
    return replace(job, status=to, updated_at=now, error=error)


def mark_processing(job: GenerationJob, *, now: datetime) -> GenerationJob:
    """queued の Generation_Job を processing にする。"""
    return transition(job, JobStatus.PROCESSING, now=now)


def mark_succeeded(job: GenerationJob, *, now: datetime) -> GenerationJob:
    """processing の Generation_Job を succeeded にする。"""
    return transition(job, JobStatus.SUCCEEDED, now=now)


def mark_failed(job: GenerationJob, *, now: datetime, error: ErrorBody) -> GenerationJob:
    """queued または processing の Generation_Job を failed にする。"""
    return transition(job, JobStatus.FAILED, now=now, error=error)
