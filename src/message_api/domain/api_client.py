"""API_Client の設定と認証・認可の判定（要件 1、22.1、22.2）。

AWS に依存しない純粋な型と関数だけを置く。
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from dataclasses import dataclass, field

# 操作名（design の「API エンドポイントと操作」の表）
PLATFORMS_READ = "platforms:read"
STYLE_PRESETS_READ = "style_presets:read"
JOBS_CREATE = "jobs:create"
JOBS_REGENERATE = "jobs:regenerate"
JOBS_READ = "jobs:read"
CANDIDATES_READ = "candidates:read"
OWNERS_DELETE = "owners:delete"
PROJECTS_READ = "projects:read"
PROJECTS_WRITE = "projects:write"
EVENTS_READ = "events:read"
EVENTS_WRITE = "events:write"
INFO_READ = "info:read"
INFO_WRITE = "info:write"
DOCUMENTS_READ = "documents:read"
DOCUMENTS_WRITE = "documents:write"

ALL_OPERATIONS: frozenset[str] = frozenset(
    {
        PLATFORMS_READ,
        STYLE_PRESETS_READ,
        JOBS_CREATE,
        JOBS_REGENERATE,
        JOBS_READ,
        CANDIDATES_READ,
        OWNERS_DELETE,
        PROJECTS_READ,
        PROJECTS_WRITE,
        EVENTS_READ,
        EVENTS_WRITE,
        INFO_READ,
        INFO_WRITE,
        DOCUMENTS_READ,
        DOCUMENTS_WRITE,
    }
)

# (メソッド, リソースのパターン) と操作名の対応。{...} は任意の 1 セグメントに一致する。
ROUTES: tuple[tuple[str, str, str], ...] = (
    ("GET", "/v1/platforms", PLATFORMS_READ),
    ("GET", "/v1/style-presets", STYLE_PRESETS_READ),
    ("POST", "/v1/projects/{project_id}/generation-jobs", JOBS_CREATE),
    ("POST", "/v1/projects/{project_id}/generation-jobs/{job_id}/regenerations", JOBS_REGENERATE),
    ("GET", "/v1/projects/{project_id}/generation-jobs/{job_id}", JOBS_READ),
    ("GET", "/v1/projects/{project_id}/candidates", CANDIDATES_READ),
    ("GET", "/v1/projects/{project_id}/candidates/{candidate_id}", CANDIDATES_READ),
    ("DELETE", "/v1/owners/{owner_id}", OWNERS_DELETE),
    # リソース（Project・Event・Info・Document）
    ("POST", "/v1/projects", PROJECTS_WRITE),
    ("GET", "/v1/projects", PROJECTS_READ),
    ("GET", "/v1/projects/{project_id}", PROJECTS_READ),
    ("PATCH", "/v1/projects/{project_id}", PROJECTS_WRITE),
    ("DELETE", "/v1/projects/{project_id}", PROJECTS_WRITE),
    ("POST", "/v1/projects/{project_id}/events", EVENTS_WRITE),
    ("GET", "/v1/projects/{project_id}/events", EVENTS_READ),
    ("GET", "/v1/events", EVENTS_READ),
    ("GET", "/v1/projects/{project_id}/events/{event_id}", EVENTS_READ),
    ("PATCH", "/v1/projects/{project_id}/events/{event_id}", EVENTS_WRITE),
    ("DELETE", "/v1/projects/{project_id}/events/{event_id}", EVENTS_WRITE),
    ("GET", "/v1/projects/{project_id}/info", INFO_READ),
    ("GET", "/v1/projects/{project_id}/info/{key}", INFO_READ),
    ("PUT", "/v1/projects/{project_id}/info/{key}", INFO_WRITE),
    ("DELETE", "/v1/projects/{project_id}/info/{key}", INFO_WRITE),
    ("POST", "/v1/projects/{project_id}/documents", DOCUMENTS_WRITE),
    ("GET", "/v1/projects/{project_id}/documents", DOCUMENTS_READ),
    ("GET", "/v1/projects/{project_id}/documents/{document_id}", DOCUMENTS_READ),
    ("PATCH", "/v1/projects/{project_id}/documents/{document_id}", DOCUMENTS_WRITE),
    ("DELETE", "/v1/projects/{project_id}/documents/{document_id}", DOCUMENTS_WRITE),
    ("GET", "/v1/projects/{project_id}/events/{event_id}/info", INFO_READ),
    ("GET", "/v1/projects/{project_id}/events/{event_id}/info/{key}", INFO_READ),
    ("PUT", "/v1/projects/{project_id}/events/{event_id}/info/{key}", INFO_WRITE),
    ("DELETE", "/v1/projects/{project_id}/events/{event_id}/info/{key}", INFO_WRITE),
    ("POST", "/v1/projects/{project_id}/events/{event_id}/documents", DOCUMENTS_WRITE),
    ("GET", "/v1/projects/{project_id}/events/{event_id}/documents", DOCUMENTS_READ),
    ("GET", "/v1/projects/{project_id}/events/{event_id}/documents/{document_id}", DOCUMENTS_READ),
    (
        "PATCH",
        "/v1/projects/{project_id}/events/{event_id}/documents/{document_id}",
        DOCUMENTS_WRITE,
    ),
    (
        "DELETE",
        "/v1/projects/{project_id}/events/{event_id}/documents/{document_id}",
        DOCUMENTS_WRITE,
    ),
)

# 既定値と範囲（要件 21.3、22.1、22.2）
DEFAULT_RETENTION_DAYS = 365
DEFAULT_RATE_LIMIT_PER_SECOND = 10
DEFAULT_DAILY_JOB_LIMIT = 1_000
RETENTION_DAYS_RANGE = (1, 3_650)
RATE_LIMIT_PER_SECOND_RANGE = (1, 1_000)
DAILY_JOB_LIMIT_RANGE = (1, 1_000_000)


def _matches(pattern: str, path: str) -> bool:
    pattern_segments = pattern.strip("/").split("/")
    path_segments = path.strip("/").split("/")
    if len(pattern_segments) != len(path_segments):
        return False
    for expected, actual in zip(pattern_segments, path_segments, strict=True):
        if expected.startswith("{") and expected.endswith("}"):
            if not actual:
                return False
        elif expected != actual:
            return False
    return True


def operation_for(method: str, path: str) -> str | None:
    """メソッドとパス（リソースのパターン、または実際のパス）から操作名を返す。

    ``/health`` は認証不要なので None。未知の経路も None。
    """
    method = method.upper()
    for route_method, pattern, operation in ROUTES:
        if route_method == method and _matches(pattern, path):
            return operation
    return None


def hash_token(token: str) -> str:
    """トークンの SHA-256 を 16 進文字列で返す（トークンは平文で保存しない）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def verify_token(token: str, token_hash: str) -> bool:
    """トークンが保存済みのハッシュと一致するかを、定数時間の比較で判定する。"""
    return hmac.compare_digest(hash_token(token).encode("ascii"), token_hash.encode("utf-8"))


def _check_range(name: str, value: int, bounds: tuple[int, int]) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} は整数にしてください")
    low, high = bounds
    if not low <= value <= high:
        raise ValueError(f"{name} は {low} 以上 {high} 以下にしてください: {value}")


@dataclass(frozen=True)
class ApiClientConfig:
    """API_Client の設定。

    ``token_hashes`` には有効な認証情報のハッシュだけを入れる（失効したものは含めない）。
    新規登録時の ``allowed_operations`` は空（要件 1.10）。
    """

    client_id: str
    allowed_operations: frozenset[str] = frozenset()
    retention_days: int = DEFAULT_RETENTION_DAYS
    rate_limit_per_second: int = DEFAULT_RATE_LIMIT_PER_SECOND
    daily_job_limit: int = DEFAULT_DAILY_JOB_LIMIT
    usage_identifier_key: str = ""
    token_hashes: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.client_id:
            raise ValueError("client_id は空にできません")
        unknown = set(self.allowed_operations) - ALL_OPERATIONS
        if unknown:
            raise ValueError(f"未知の操作です: {sorted(unknown)}")
        _check_range("retention_days", self.retention_days, RETENTION_DAYS_RANGE)
        _check_range(
            "rate_limit_per_second", self.rate_limit_per_second, RATE_LIMIT_PER_SECOND_RANGE
        )
        _check_range("daily_job_limit", self.daily_job_limit, DAILY_JOB_LIMIT_RANGE)


def authenticate(token: str, clients: Iterable[ApiClientConfig]) -> ApiClientConfig | None:
    """トークンに一致する有効な認証情報を持つ API_Client を返す。登録なし・失効は None。"""
    if not token:
        return None
    matched: ApiClientConfig | None = None
    # 一致の有無で処理時間が変わらないよう、見つかっても最後まで比較する
    for client in clients:
        for token_hash in client.token_hashes:
            if verify_token(token, token_hash) and matched is None:
                matched = client
    return matched


def is_allowed(client: ApiClientConfig, operation: str | None) -> bool:
    """API_Client が操作を許可されているか。操作が不明（None）なら False。"""
    return operation is not None and operation in client.allowed_operations
