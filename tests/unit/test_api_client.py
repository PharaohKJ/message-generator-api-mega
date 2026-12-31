"""API_Client の純粋な判定のテスト（要件 1、22.1、22.2）。"""

from __future__ import annotations

from collections import Counter

import pytest

from message_api.domain.api_client import (
    ALL_OPERATIONS,
    ROUTES,
    ApiClientConfig,
    authenticate,
    hash_token,
    is_allowed,
    operation_for,
    verify_token,
)

RESOURCE_PREFIXES = {"projects", "events", "info", "documents"}


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/v1/platforms", "platforms:read"),
        ("GET", "/v1/style-presets", "style_presets:read"),
        ("POST", "/v1/projects/{project_id}/generation-jobs", "jobs:create"),
        (
            "POST",
            "/v1/projects/{project_id}/generation-jobs/{job_id}/regenerations",
            "jobs:regenerate",
        ),
        ("POST", "/v1/projects/p1/generation-jobs/abc/regenerations", "jobs:regenerate"),
        ("GET", "/v1/projects/{project_id}/generation-jobs/{job_id}", "jobs:read"),
        ("GET", "/v1/projects/{project_id}/candidates", "candidates:read"),
        ("GET", "/v1/projects/{project_id}/candidates/{candidate_id}", "candidates:read"),
        ("DELETE", "/v1/owners/{owner_id}", "owners:delete"),
        ("POST", "/v1/projects", "projects:write"),
        ("GET", "/v1/projects", "projects:read"),
        ("GET", "/v1/projects/p1", "projects:read"),
        ("PATCH", "/v1/projects/p1", "projects:write"),
        ("DELETE", "/v1/projects/p1", "projects:write"),
        ("POST", "/v1/projects/p1/events", "events:write"),
        ("GET", "/v1/projects/p1/events", "events:read"),
        ("GET", "/v1/events", "events:read"),
        ("GET", "/v1/projects/p1/events/e1", "events:read"),
        ("PATCH", "/v1/projects/p1/events/e1", "events:write"),
        ("DELETE", "/v1/projects/p1/events/e1", "events:write"),
        ("GET", "/v1/projects/p1/info", "info:read"),
        ("GET", "/v1/projects/p1/info/会場", "info:read"),
        ("PUT", "/v1/projects/p1/info/会場", "info:write"),
        ("DELETE", "/v1/projects/p1/info/会場", "info:write"),
        ("GET", "/v1/projects/p1/events/e1/info", "info:read"),
        ("PUT", "/v1/projects/p1/events/e1/info/k", "info:write"),
        ("POST", "/v1/projects/p1/documents", "documents:write"),
        ("GET", "/v1/projects/p1/documents/d1", "documents:read"),
        ("PATCH", "/v1/projects/p1/events/e1/documents/d1", "documents:write"),
        ("DELETE", "/v1/projects/p1/events/e1/documents/d1", "documents:write"),
        ("GET", "/v1/projects/p1/events/e1/documents", "documents:read"),
        ("PUT", "/v1/projects/p1", None),
        ("get", "/v1/platforms", "platforms:read"),
        ("GET", "/health", None),
        ("PUT", "/v1/platforms", None),
        ("GET", "/v1/unknown", None),
    ],
)
def test_operation_for(method: str, path: str, expected: str | None) -> None:
    assert operation_for(method, path) == expected


def test_routes_cover_all_operations() -> None:
    assert {operation for _, _, operation in ROUTES} == ALL_OPERATIONS


def test_new_client_allows_nothing() -> None:
    client = ApiClientConfig(client_id="a")
    assert client.allowed_operations == frozenset()
    assert (client.retention_days, client.rate_limit_per_second, client.daily_job_limit) == (
        365,
        10,
        1000,
    )
    assert not any(is_allowed(client, op) for op in ALL_OPERATIONS)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"retention_days": 0},
        {"retention_days": 3651},
        {"rate_limit_per_second": 0},
        {"rate_limit_per_second": 1001},
        {"daily_job_limit": 0},
        {"daily_job_limit": 1_000_001},
        {"allowed_operations": frozenset({"jobs:unknown"})},
    ],
)
def test_config_rejects_out_of_range(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ApiClientConfig(client_id="a", **kwargs)  # type: ignore[arg-type]


def test_config_accepts_boundaries() -> None:
    ApiClientConfig("a", retention_days=1, rate_limit_per_second=1, daily_job_limit=1)
    ApiClientConfig("a", retention_days=3650, rate_limit_per_second=1000, daily_job_limit=1_000_000)


def test_hash_and_verify_token() -> None:
    digest = hash_token("secret")
    assert len(digest) == 64 and digest != "secret"
    assert verify_token("secret", digest)
    assert not verify_token("other", digest)


def test_authenticate_matches_either_of_two_valid_hashes() -> None:
    client = ApiClientConfig("a", token_hashes=(hash_token("old"), hash_token("new")))
    other = ApiClientConfig("b", token_hashes=(hash_token("b-token"),))
    assert authenticate("old", [other, client]) == client
    assert authenticate("new", [other, client]) == client
    assert authenticate("b-token", [other, client]) == other


def test_authenticate_rejects_unknown_empty_and_revoked() -> None:
    client = ApiClientConfig("a", token_hashes=(hash_token("new"),))  # old は失効済み
    assert authenticate("old", [client]) is None
    assert authenticate("", [client]) is None
    assert authenticate("new", []) is None


def test_is_allowed() -> None:
    client = ApiClientConfig("a", allowed_operations=frozenset({"jobs:read"}))
    assert is_allowed(client, "jobs:read")
    assert not is_allowed(client, "jobs:create")
    assert not is_allowed(client, None)


def test_routes_に重複がなく_操作ごとの数が_design_の表と一致する() -> None:
    keys = [(method, pattern) for method, pattern, _ in ROUTES]
    assert len(keys) == len(set(keys))
    counts = Counter(operation for _, _, operation in ROUTES)
    assert {name: counts[name] for name in counts if name.split(":")[0] in RESOURCE_PREFIXES} == {
        "projects:read": 2,
        "projects:write": 3,
        "events:read": 3,
        "events:write": 3,
        "info:read": 4,
        "info:write": 4,
        "documents:read": 4,
        "documents:write": 6,
    }


def test_リソースの操作は_all_operations_に入っている() -> None:
    resource_operations = {op for _, _, op in ROUTES if op.split(":")[0] in RESOURCE_PREFIXES}
    assert resource_operations <= ALL_OPERATIONS
    assert len(resource_operations) == 8
