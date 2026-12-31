"""ドメインの列挙と、Generation_Job の状態遷移の検査。

値の文字列は API と DynamoDB でそのまま使うため、英語の識別子にそろえる。
"""

from __future__ import annotations

from enum import StrEnum


class GenerationMode(StrEnum):
    """依頼する処理の種類（要件 Glossary: Generation_Mode）。"""

    GENERATE = "generate"
    FROM_BULLETS = "from_bullets"
    PROOFREAD = "proofread"


class JobStatus(StrEnum):
    """Generation_Job の状態（要件 2.3）。"""

    QUEUED = "queued"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class ProofreadLevel(StrEnum):
    """校正でどこまで直すかの指定（要件 5.7、5.8、5.11）。"""

    MINIMAL = "minimal"
    STANDARD = "standard"
    REWRITE = "rewrite"


class UrlPolicy(StrEnum):
    """イベント URL（event_info.url）を本文に書くかどうかの方針（REQ-04）。

    required: 本文に書く。書かれていなければ記載漏れの警告を付ける（既定）。
    optional: 書いてもよい。書かれていなくても警告しない。
    omit: 本文には書かない。書かれていなくても警告しない。
    """

    REQUIRED = "required"
    OPTIONAL = "optional"
    OMIT = "omit"


class ChangeKind(StrEnum):
    """校正の変更の種別（要件 5.4）。"""

    TYPO = "typo"  # 誤字脱字
    GRAMMAR = "grammar"  # 文法
    NOTATION = "notation"  # 表記ゆれ
    STYLE = "style"  # 文体
    LENGTH_ADJUSTMENT = "length_adjustment"  # 文字数調整


class DeliveryMode(StrEnum):
    """結果の返し方（要件 17.1）。初版は sync だけに対応し、残りは将来の値として持つ。"""

    SYNC = "sync"
    CALLBACK = "callback"
    PUBSUB = "pubsub"


class WarningKind(StrEnum):
    """Candidate または Result_Envelope に付ける警告の種別。"""

    LENGTH_EXCEEDED = "length_exceeded"  # 文字数超過（要件 7.7）
    HASHTAG_EXCEEDED = "hashtag_exceeded"  # ハッシュタグ数の超過（要件 7.12）
    LENGTH_SHORTFALL = "length_shortfall"  # 文字数上限のための不足（要件 7.9）
    DUPLICATE_SHORTFALL = "duplicate_shortfall"  # 既出の案との重複による不足（要件 11.5）
    HASHTAG_COUNT_CAPPED = "hashtag_count_capped"  # ハッシュタグ数を上限に置換（要件 7.13）
    CONTENT_POLICY_REMOVED = "content_policy_removed"  # 違反による除外（要件 13.3、将来）
    CONSISTENCY = "consistency"  # 日時・URL の整合性（要件 12）


class ConsistencyKind(StrEnum):
    """Consistency_Warning の種別（Glossary）。"""

    MISMATCH = "mismatch"  # 不一致
    MISSING = "missing"  # 記載漏れ


class ConsistencyTarget(StrEnum):
    """照合の対象（要件 12.5）。"""

    CANDIDATE = "candidate"
    DRAFT_MESSAGE = "draft_message"


class ConsistencyValueType(StrEnum):
    """照合する値の種類（要件 12.2）。"""

    DATE = "date"
    TIME = "time"
    URL = "url"


class ReflectionStatus(StrEnum):
    """Bullet_Points の項目の反映状況（要件 4.3）。"""

    REFLECTED = "reflected"
    NOT_REFLECTED = "not_reflected"


class MessageType(StrEnum):
    """メッセージの種類。初版は sns_post だけ（要件 20）。"""

    SNS_POST = "sns_post"


class ReferenceMethod(StrEnum):
    """Reference_Message の指定の方法（要件 9.7）。"""

    CANDIDATE_ID = "candidate_id"
    DIRECT = "direct"
    AUTO_SELECTED = "auto_selected"  # 将来版（要件 25）


class ErrorCode(StrEnum):
    """エラーコード（design の対応表）。将来版・予約のコードも含む。"""

    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    INVALID_REQUEST = "invalid_request"
    UNSUPPORTED_VALUE = "unsupported_value"
    UNSUPPORTED_DELIVERY_MODE = "unsupported_delivery_mode"
    UNKNOWN_STYLE_PRESET = "unknown_style_preset"
    REFERENCE_NOT_FOUND = "reference_not_found"
    CANDIDATE_NOT_IN_PARENT_JOB = "candidate_not_in_parent_job"
    REQUEST_TOO_LARGE = "request_too_large"
    NOT_FOUND = "not_found"
    PARENT_JOB_NOT_SUCCEEDED = "parent_job_not_succeeded"
    IDEMPOTENCY_KEY_CONFLICT = "idempotency_key_conflict"
    LENGTH_LIMIT_UNMET = "length_limit_unmet"
    NO_NEW_CANDIDATE = "no_new_candidate"
    CONTENT_POLICY_VIOLATION = "content_policy_violation"  # 予約（初版では発生しない）
    CONTENT_CHECK_UNAVAILABLE = "content_check_unavailable"  # 予約（初版では発生しない）
    MODEL_UNAVAILABLE = "model_unavailable"
    RATE_LIMIT_EXCEEDED = "rate_limit_exceeded"
    DAILY_QUOTA_EXCEEDED = "daily_quota_exceeded"
    TIMEOUT = "timeout"
    INVALID_CALLBACK_URL = "invalid_callback_url"  # 次版（要件 18.8）
    INTERNAL_ERROR = "internal_error"  # 予期しない障害（HTTP 500、retryable=false。要件 14.8）
    SERVICE_UNAVAILABLE = "service_unavailable"  # サービスが一時的に使えない（503。要件 14.1）
    RESOURCE_LIMIT_EXCEEDED = "resource_limit_exceeded"  # Info・Document の件数の上限（422）
    CONCURRENT_UPDATE = "concurrent_update"  # 楽観ロックの競合が続いた（409）


# 許される状態遷移（要件 2.4）。succeeded と failed からの遷移はない。
_ALLOWED_TRANSITIONS: frozenset[tuple[JobStatus, JobStatus]] = frozenset(
    {
        (JobStatus.QUEUED, JobStatus.PROCESSING),
        (JobStatus.QUEUED, JobStatus.FAILED),
        (JobStatus.PROCESSING, JobStatus.SUCCEEDED),
        (JobStatus.PROCESSING, JobStatus.FAILED),
    }
)


def can_transition(from_status: JobStatus, to_status: JobStatus) -> bool:
    """状態の遷移が許されるかを返す。

    許すのは queued→processing、queued→failed、processing→succeeded、
    processing→failed の 4 通りだけ。
    """
    return (from_status, to_status) in _ALLOWED_TRANSITIONS
