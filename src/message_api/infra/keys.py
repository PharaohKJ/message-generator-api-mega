"""DynamoDB 単一テーブルのキー設計（design の「DynamoDB の単一テーブル設計」）。

キーの組み立てはすべてこのモジュールに集める。保存側（JobRepository など）と
検索側（Message_History）が同じ関数を使い、キーの形がずれないようにする。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

# GSI の名前（cdk/stacks/data_stack.py の GSI1_NAME / GSI2_NAME と同じ値）
GSI1_NAME = "GSI1"
GSI2_NAME = "GSI2"

# SK の接頭辞
JOB_SK_PREFIX = "JOB#"
CANDIDATE_SK_PREFIX = "CAND#"

# GSI1SK の固定値
JOB_GSI1SK = "JOB"
CANDIDATE_GSI1SK = "CAND"

_SECONDS_PER_DAY = 24 * 60 * 60


def format_created_at(value: datetime) -> str:
    """日時を、辞書順で時系列になる固定幅の UTC 文字列にする。

    形式は ``YYYY-MM-DDTHH:MM:SS.ffffffZ``（マイクロ秒まで、常に 27 文字）。
    タイムゾーンのない日時は曖昧になるので受け付けない。
    """
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("日時にはタイムゾーンが必要です")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_ttl(created_at: datetime, ttl_days: int) -> int:
    """作成日時から保持期間（日数）後の Unix 時間（秒）を返す。"""
    if ttl_days < 0:
        raise ValueError("保持期間の日数は 0 以上にしてください")
    return int((created_at.astimezone(UTC) + timedelta(days=ttl_days)).timestamp())


def owner_partition_key(client_id: str, owner_id: str) -> str:
    """Owner 単位のパーティションキー（Generation_Job と Candidate が共有する）。"""
    return f"CLIENT#{client_id}#OWNER#{owner_id}"


def job_sort_key(created_at: datetime, job_id: str) -> str:
    return f"{JOB_SK_PREFIX}{format_created_at(created_at)}#{job_id}"


def candidate_sort_key(created_at: datetime, candidate_id: str) -> str:
    return f"{CANDIDATE_SK_PREFIX}{format_created_at(created_at)}#{candidate_id}"


def job_gsi1_pk(job_id: str) -> str:
    return f"JOB#{job_id}"


def candidate_gsi1_pk(candidate_id: str) -> str:
    return f"CAND#{candidate_id}"


def event_gsi2_pk(client_id: str, owner_id: str, event_ref: str) -> str:
    """Event_Ref ごとの比較対象を引く GSI2 のパーティションキー。"""
    return f"{owner_partition_key(client_id, owner_id)}#EVENT#{event_ref}"


def event_gsi2_sk(created_at: datetime, candidate_id: str) -> str:
    return f"{format_created_at(created_at)}#{candidate_id}"


def job_keys(client_id: str, owner_id: str, job_id: str, created_at: datetime) -> dict[str, str]:
    """Generation_Job の PK・SK・GSI1 のキー属性。"""
    return {
        "PK": owner_partition_key(client_id, owner_id),
        "SK": job_sort_key(created_at, job_id),
        "GSI1PK": job_gsi1_pk(job_id),
        "GSI1SK": JOB_GSI1SK,
    }


def candidate_keys(
    client_id: str,
    owner_id: str,
    candidate_id: str,
    created_at: datetime,
    event_ref: str | None = None,
) -> dict[str, str]:
    """Candidate の PK・SK・GSI1 のキー属性。Event_Ref があれば GSI2 も付ける。"""
    keys = {
        "PK": owner_partition_key(client_id, owner_id),
        "SK": candidate_sort_key(created_at, candidate_id),
        "GSI1PK": candidate_gsi1_pk(candidate_id),
        "GSI1SK": CANDIDATE_GSI1SK,
    }
    if event_ref:
        keys["GSI2PK"] = event_gsi2_pk(client_id, owner_id, event_ref)
        keys["GSI2SK"] = event_gsi2_sk(created_at, candidate_id)
    return keys
