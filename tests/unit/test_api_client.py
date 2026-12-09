"""API_Client の純粋な判定のテスト（要件 1、22.1、22.2）。"""

from __future__ import annotations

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


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/v1/platforms", "platforms:read"),
        ("GET", "/v1/style-presets", "style_presets:read"),
        ("POST", "/v1/generation-jobs", "jobs:create"),
        ("POST", "/v1/generation-jobs/{job_id}/regenerations", "jobs:regenerate"),
        ("POST", "/v1/generation-jobs/abc/regenerations", "jobs:regenerate"),
        ("GET", "/v1/generation-jobs/{job_id}", "jobs:read"),
        ("GET", "/v1/candidates", "candidates:read"),
        ("GET", "/v1/candidates/{candidate_id}", "candidates:read"),
        ("DELETE", "/v1/owners/{owner_id}", "owners:delete"),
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
