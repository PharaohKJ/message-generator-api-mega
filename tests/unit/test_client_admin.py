"""運用者向けの管理操作のテスト（ストアはフェイク）。"""

from __future__ import annotations

import dataclasses

import pytest

from message_api.app.client_admin import (
    generate_token,
    grant_operations,
    register_client,
    reissue_credentials,
    revoke_credentials,
    revoke_operations,
    set_limits,
)
from message_api.domain.api_client import ApiClientConfig, hash_token


class FakeStore:
    def __init__(self) -> None:
        self.profiles: dict[str, ApiClientConfig] = {}
        self.tokens: dict[str, set[str]] = {}

    def get_client(self, client_id: str) -> ApiClientConfig | None:
        profile = self.profiles.get(client_id)
        if profile is None:
            return None
        return dataclasses.replace(profile, token_hashes=tuple(sorted(self.tokens[client_id])))

    def put_client(self, config: ApiClientConfig) -> None:
        self.profiles[config.client_id] = dataclasses.replace(config, token_hashes=())
        self.tokens.setdefault(config.client_id, set())

    def add_token(self, client_id: str, token_hash: str) -> None:
        self.tokens[client_id].add(token_hash)

    def revoke_token(self, client_id: str, token_hash: str) -> None:
        self.tokens[client_id].discard(token_hash)


def test_generate_token_is_long_and_unique() -> None:
    tokens = {generate_token() for _ in range(50)}
    assert len(tokens) == 50
    assert all(len(t) >= 43 for t in tokens)


def test_register_has_no_operations_and_stores_only_hash() -> None:
    store = FakeStore()
    token = register_client(store, "client-a")
    client = store.get_client("client-a")
    assert client is not None
    assert client.allowed_operations == frozenset()
    assert client.token_hashes == (hash_token(token),)
    assert token not in repr(store.profiles) + repr(store.tokens)
    assert client.usage_identifier_key


def test_usage_identifier_key_is_unique_per_client_and_overridable() -> None:
    store = FakeStore()
    register_client(store, "a")
    register_client(store, "b")
    register_client(store, "c", usage_identifier_key="fixed")
    a, b, c = (store.get_client(i) for i in "abc")
    assert a and b and c
    assert a.usage_identifier_key != b.usage_identifier_key
    assert c.usage_identifier_key == "fixed"


@pytest.mark.parametrize("client_id", ["", "a#b", "a b", "x" * 65, "日本語"])
def test_register_rejects_invalid_client_id(client_id: str) -> None:
    with pytest.raises(ValueError):
        register_client(FakeStore(), client_id)


def test_register_rejects_duplicate_and_keeps_existing_tokens() -> None:
    store = FakeStore()
    token = register_client(store, "client-a")
    with pytest.raises(ValueError):
        register_client(store, "client-a")
    client = store.get_client("client-a")
    assert client is not None
    assert client.token_hashes == (hash_token(token),)


def test_register_rejects_out_of_range_without_saving() -> None:
    store = FakeStore()
    with pytest.raises(ValueError):
        register_client(store, "client-a", retention_days=0)
    assert store.get_client("client-a") is None


def test_grant_and_revoke_operations() -> None:
    store = FakeStore()
    register_client(store, "client-a")
    grant_operations(store, "client-a", ["jobs:create", "jobs:read"])
    grant_operations(store, "client-a", ["platforms:read"])
    client = store.get_client("client-a")
    assert client is not None
    assert client.allowed_operations == {"jobs:create", "jobs:read", "platforms:read"}
    revoke_operations(store, "client-a", ["jobs:read"])
    client = store.get_client("client-a")
    assert client is not None
    assert client.allowed_operations == {"jobs:create", "platforms:read"}
    assert len(client.token_hashes) == 1


def test_unknown_operation_is_rejected_and_nothing_changes() -> None:
    store = FakeStore()
    register_client(store, "client-a")
    with pytest.raises(ValueError):
        grant_operations(store, "client-a", ["jobs:create", "nope"])
    with pytest.raises(ValueError):
        revoke_operations(store, "client-a", ["nope"])
    client = store.get_client("client-a")
    assert client is not None
    assert client.allowed_operations == frozenset()


def test_operations_on_unregistered_client_are_rejected() -> None:
    store = FakeStore()
    with pytest.raises(ValueError):
        grant_operations(store, "none", ["jobs:read"])
    with pytest.raises(ValueError):
        reissue_credentials(store, "none")
    with pytest.raises(ValueError):
        set_limits(store, "none", retention_days=10)


def test_reissue_keeps_old_token_until_revoked() -> None:
    store = FakeStore()
    old = register_client(store, "client-a")
    new = reissue_credentials(store, "client-a")
    client = store.get_client("client-a")
    assert client is not None
    assert set(client.token_hashes) == {hash_token(old), hash_token(new)}
    revoke_credentials(store, "client-a", old)
    client = store.get_client("client-a")
    assert client is not None
    assert client.token_hashes == (hash_token(new),)


def test_revoke_accepts_hash_and_rejects_missing() -> None:
    store = FakeStore()
    token = register_client(store, "client-a")
    with pytest.raises(ValueError):
        revoke_credentials(store, "client-a", "unknown-token")
    with pytest.raises(ValueError):
        revoke_credentials(store, "client-a", hash_token("unknown-token"))
    revoke_credentials(store, "client-a", hash_token(token))
    client = store.get_client("client-a")
    assert client is not None
    assert client.token_hashes == ()


def test_set_limits_updates_only_given_values() -> None:
    store = FakeStore()
    register_client(store, "client-a")
    set_limits(store, "client-a", retention_days=30)
    set_limits(store, "client-a", daily_job_limit=5)
    client = store.get_client("client-a")
    assert client is not None
    assert (client.retention_days, client.rate_limit_per_second, client.daily_job_limit) == (
        30,
        10,
        5,
    )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"retention_days": 0},
        {"retention_days": 3_651},
        {"rate_limit_per_second": 0},
        {"rate_limit_per_second": 1_001},
        {"daily_job_limit": 0},
        {"daily_job_limit": 1_000_001},
        {"retention_days": 30, "daily_job_limit": 0},
    ],
)
def test_set_limits_rejects_out_of_range_and_keeps_values(kwargs: dict[str, int]) -> None:
    store = FakeStore()
    register_client(store, "client-a")
    with pytest.raises(ValueError):
        set_limits(store, "client-a", **kwargs)
    client = store.get_client("client-a")
    assert client is not None
    assert (client.retention_days, client.rate_limit_per_second, client.daily_job_limit) == (
        365,
        10,
        1_000,
    )


def test_set_limits_accepts_boundaries() -> None:
    store = FakeStore()
    register_client(store, "client-a")
    set_limits(
        store, "client-a", retention_days=3_650, rate_limit_per_second=1, daily_job_limit=1_000_000
    )
    set_limits(store, "client-a", retention_days=1, rate_limit_per_second=1_000, daily_job_limit=1)
