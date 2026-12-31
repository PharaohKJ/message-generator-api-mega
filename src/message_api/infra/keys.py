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


# --- Project・Event・Info・Document・Tag（プロジェクト・イベント中心の構造） ---
# 同じ Owner の PK の中に、SK の接頭辞で種類を分けて置く。接頭辞は互いに前方一致しない
# （``PROJECT#``、``PD#<pid>#EV#``、``PD#<pid>#EVD#`` など）。ID は英数字と ``_`` だけ、
# Tag は ``#`` を含められない規則なので、区切りの ``#`` と衝突しない。
PROJECT_SK_PREFIX = "PROJECT#"
TAG_PROJECT_SK_PREFIX = "TAGP#"
TAG_EVENT_SK_PREFIX = "TAGE#"


def project_sk(project_id: str) -> str:
    """Project の根の SK。"""
    return f"{PROJECT_SK_PREFIX}{project_id}"


def project_scope_prefix(project_id: str) -> str:
    """Project 配下のすべての項目（Event、Info、Document、Job、Candidate）に共通の SK の接頭辞。"""
    return f"PD#{project_id}#"


def event_sk(project_id: str, event_id: str) -> str:
    """Event の根の SK。"""
    return f"PD#{project_id}#EV#{event_id}"


def event_list_prefix(project_id: str) -> str:
    """Project の Event の一覧に使う SK の接頭辞。"""
    return f"PD#{project_id}#EV#"


def info_prefix(project_id: str, event_id: str | None = None) -> str:
    """Info の一覧に使う SK の接頭辞。``event_id`` があれば Event の Info。"""
    if event_id is None:
        return f"PD#{project_id}#INFO#"
    return f"PD#{project_id}#EVD#{event_id}#INFO#"


def info_sk(project_id: str, key: str, event_id: str | None = None) -> str:
    """Info の SK。key は末尾に置くので ``#`` を含んでもよい。"""
    return f"{info_prefix(project_id, event_id)}{key}"


def document_prefix(project_id: str, event_id: str | None = None) -> str:
    """Document の一覧に使う SK の接頭辞。``event_id`` があれば Event の Document。"""
    if event_id is None:
        return f"PD#{project_id}#DOC#"
    return f"PD#{project_id}#EVD#{event_id}#DOC#"


def document_sk(project_id: str, document_id: str, event_id: str | None = None) -> str:
    return f"{document_prefix(project_id, event_id)}{document_id}"


def tag_project_prefix(tag: str) -> str:
    """Project の Tag の索引で、ある Tag の項目を引く SK の接頭辞。"""
    return f"{TAG_PROJECT_SK_PREFIX}{tag}#"


def tag_project_sk(tag: str, project_id: str) -> str:
    return f"{tag_project_prefix(tag)}{project_id}"


def tag_event_prefix(tag: str, project_id: str | None = None) -> str:
    """Event の Tag の索引の SK の接頭辞。``project_id`` があれば、その Project の Event だけ。"""
    if project_id is None:
        return f"{TAG_EVENT_SK_PREFIX}{tag}#"
    return f"{TAG_EVENT_SK_PREFIX}{tag}#{project_id}#"


def tag_event_sk(tag: str, project_id: str, event_id: str) -> str:
    return f"{tag_event_prefix(tag, project_id)}{event_id}"


def project_job_sort_key(project_id: str, created_at: datetime, job_id: str) -> str:
    """Project 配下の Generation_Job の SK。"""
    return f"PD#{project_id}#JOB#{format_created_at(created_at)}#{job_id}"


def project_candidate_prefix(project_id: str) -> str:
    """Project の生成履歴（Candidate）の一覧に使う SK の接頭辞。"""
    return f"PD#{project_id}#CAND#"


def project_candidate_sort_key(project_id: str, created_at: datetime, candidate_id: str) -> str:
    """Project 配下の Candidate の SK。"""
    return f"{project_candidate_prefix(project_id)}{format_created_at(created_at)}#{candidate_id}"


def project_gsi2_pk(client_id: str, owner_id: str, project_id: str, event_id: str | None) -> str:
    """重複の回避に使う比較対象の GSI2 のパーティションキー。Event がなければ ``-``。"""
    opk = owner_partition_key(client_id, owner_id)
    return f"{opk}#P#{project_id}#E#{event_id or '-'}"
