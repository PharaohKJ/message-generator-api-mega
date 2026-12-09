"""オーソライザーの例・エッジのテスト（認証・権限・流量キー・反映の遅れ）。

Validates: Requirements 1.2, 1.4, 1.9, 1.10
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from message_api.api.authorizer import authorize, build_policy, extract_token
from message_api.domain.api_client import (
    ALL_OPERATIONS,
    ROUTES,
    ApiClientConfig,
    hash_token,
    operation_for,
)

BASE = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod"


def arn(method: str = "POST", path: str = "/v1/generation-jobs") -> str:
    return f"{BASE}/{method}{path}"


def event(authorization: str | None, method_arn: str | None = None) -> dict[str, Any]:
    headers = {} if authorization is None else {"Authorization": authorization}
    return {"type": "REQUEST", "methodArn": method_arn or arn(), "headers": headers}


class MutableStore:
    """登録内容を差し替えられるフェイクのストア。"""

    def __init__(self, client: ApiClientConfig | None = None) -> None:
        self.client = client

    def get_by_token_hash(self, token_hash: str) -> ApiClientConfig | None:
        if self.client and token_hash in self.client.token_hashes:
            return self.client
        return None


def make_client(
    *operations: str, tokens: tuple[str, ...] = ("tok",), key: str = "k"
) -> ApiClientConfig:
    return ApiClientConfig(
        "client-a",
        allowed_operations=frozenset(operations),
        usage_identifier_key=key,
        token_hashes=tuple(hash_token(t) for t in tokens),
    )


def resources(response: dict[str, Any], effect: str) -> set[str]:
    return {
        r
        for s in response["policyDocument"]["Statement"]
        if s["Effect"] == effect
        for r in s["Resource"]
    }


# --- 401（要件 1.2） ---------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    ["Bearer ", "Bearer   ", "Token abc", "abc", "Bearerabc", "Bearer a\tb"],
)
def test_malformed_authorization_headers_raise_unauthorized(header: str) -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize(event(header), MutableStore(make_client("jobs:read")))


def test_event_without_headers_key_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize({"methodArn": arn()}, MutableStore(make_client()))


def test_headers_none_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize({"methodArn": arn(), "headers": None}, MutableStore(make_client()))


def test_token_that_only_differs_in_case_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize(event("Bearer TOK"), MutableStore(make_client("jobs:read")))


def test_unauthorized_message_does_not_reveal_reason() -> None:
    messages = []
    for header, store in [
        (None, MutableStore(make_client())),
        ("Bearer unknown", MutableStore(make_client())),
        ("Bearer tok", MutableStore(None)),
    ]:
        with pytest.raises(Exception) as info:
            authorize(event(header), store)
        messages.append(str(info.value))
    assert set(messages) == {"Unauthorized"}


def test_extract_token_ignores_non_string_and_trims_whitespace() -> None:
    assert extract_token({"headers": {"authorization": 123}}) is None
    assert extract_token({"headers": {"AUTHORIZATION": "  Bearer tok  "}}) == "tok"
    assert extract_token({"headers": {}}) is None


# --- 403 と権限（要件 1.4） ---------------------------------------------------


@pytest.mark.parametrize("operation", sorted(ALL_OPERATIONS))
def test_each_single_permission_allows_only_its_own_routes(operation: str) -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client(operation)))
    allowed = resources(response, "Allow")
    denied = resources(response, "Deny")
    expected_allow = {
        f"{BASE}/{m}{re.sub(r'\{[^/}]+\}', '*', p)}" for m, p, op in ROUTES if op == operation
    }
    assert allowed == expected_allow
    assert not allowed & denied
    assert len(allowed) + len(denied) == len(ROUTES)


def test_all_permissions_leave_no_deny_statement() -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client(*ALL_OPERATIONS)))
    assert resources(response, "Deny") == set()
    assert {s["Effect"] for s in response["policyDocument"]["Statement"]} == {"Allow"}


def test_candidates_read_covers_list_and_detail() -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client("candidates:read")))
    assert resources(response, "Allow") == {
        f"{BASE}/GET/v1/candidates",
        f"{BASE}/GET/v1/candidates/*",
    }


def test_policy_does_not_depend_on_invoked_route() -> None:
    """キャッシュは経路をまたいで共有されるので、どの経路から呼んでも同じポリシーを返す。"""
    store = MutableStore(make_client("jobs:create"))
    first = authorize(event("Bearer tok", arn("POST", "/v1/generation-jobs")), store)
    second = authorize(event("Bearer tok", arn("DELETE", "/v1/owners/o-1")), store)
    assert first["policyDocument"] == second["policyDocument"]
    assert f"{BASE}/DELETE/v1/owners/*" in resources(second, "Deny")


def test_policy_resources_use_base_arn_of_method_arn() -> None:
    client = make_client("jobs:read")
    other = "arn:aws:execute-api:us-east-1:111122223333:abc/stage1/GET/v1/platforms"
    policy = build_policy(client, other)
    for statement in policy["Statement"]:
        assert all(
            r.startswith("arn:aws:execute-api:us-east-1:111122223333:abc/stage1/")
            for r in statement["Resource"]
        )


def test_every_route_resource_is_matched_by_exactly_one_effect() -> None:
    policy = build_policy(make_client("jobs:create", "owners:delete"), arn())
    flat = [(s["Effect"], r) for s in policy["Statement"] for r in s["Resource"]]
    assert len(flat) == len({r for _, r in flat}) == len(ROUTES)


def test_health_is_not_in_policy_and_has_no_operation() -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client(*ALL_OPERATIONS)))
    assert all(
        "/health" not in r for r in resources(response, "Allow") | resources(response, "Deny")
    )
    assert operation_for("GET", "/health") is None


# --- 新規登録は全操作不許可（要件 1.10） ---------------------------------------


def test_new_client_without_operations_is_authenticated_but_denied_everything() -> None:
    new_client = ApiClientConfig(
        "fresh", token_hashes=(hash_token("t"),), usage_identifier_key="kk"
    )
    response = authorize(event("Bearer t"), MutableStore(new_client))
    assert response["principalId"] == "fresh"
    assert response["context"]["allowed_operations"] == ""
    assert resources(response, "Allow") == set()
    assert len(resources(response, "Deny")) == len(ROUTES)
    assert [s["Effect"] for s in response["policyDocument"]["Statement"]] == ["Deny"]


# --- 流量キー（要件 1.9、22.1 の前提） ------------------------------------------


def test_usage_identifier_key_is_per_client_and_independent_of_route_and_token() -> None:
    a = ApiClientConfig(
        "a", usage_identifier_key="key-a", token_hashes=(hash_token("t1"), hash_token("t2"))
    )
    b = ApiClientConfig("b", usage_identifier_key="key-b", token_hashes=(hash_token("t3"),))

    class Both:
        def get_by_token_hash(self, token_hash: str) -> ApiClientConfig | None:
            return next((c for c in (a, b) if token_hash in c.token_hashes), None)

    store = Both()
    keys = {
        authorize(event(f"Bearer {t}", arn(m, p)), store)["usageIdentifierKey"]
        for t in ("t1", "t2")
        for m, p in (("GET", "/v1/platforms"), ("POST", "/v1/generation-jobs"))
    }
    assert keys == {"key-a"}
    assert authorize(event("Bearer t3"), store)["usageIdentifierKey"] == "key-b"


def test_context_values_have_types_api_gateway_accepts() -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client("jobs:read", "jobs:create")))
    assert all(isinstance(v, str | int | bool) for v in response["context"].values())
    # 操作の並びは決まった順序（キャッシュの結果が実行ごとに変わらない）
    assert response["context"]["allowed_operations"] == "jobs:create,jobs:read"


# --- 失効・権限変更の反映の遅れ（要件 1.9） --------------------------------------


class GatewayCache:
    """API Gateway のオーソライザーのキャッシュ（Authorization ヘッダをキー、TTL 付き）の模擬。"""

    def __init__(self, store: MutableStore, ttl: float = 60.0) -> None:
        self.store = store
        self.ttl = ttl
        self.now = 0.0
        self._entries: dict[str, tuple[float, dict[str, Any]]] = {}
        self.calls = 0

    def invoke(self, authorization: str, method_arn: str) -> dict[str, Any]:
        cached = self._entries.get(authorization)
        if cached and self.now - cached[0] < self.ttl:
            return cached[1]
        self.calls += 1
        response = authorize(event(authorization, method_arn), self.store)  # 401 は例外のまま伝わる
        self._entries[authorization] = (self.now, response)
        return response


def test_revocation_takes_effect_after_cache_ttl_only() -> None:
    store = MutableStore(make_client("jobs:read"))
    gateway = GatewayCache(store)
    assert (
        gateway.invoke("Bearer tok", arn("GET", "/v1/generation-jobs/j1"))["principalId"]
        == "client-a"
    )

    store.client = make_client("jobs:read", tokens=())  # 失効
    gateway.now = 59
    assert (
        gateway.invoke("Bearer tok", arn("GET", "/v1/generation-jobs/j2"))["principalId"]
        == "client-a"
    )
    assert gateway.calls == 1

    gateway.now = 60
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer tok", arn("GET", "/v1/generation-jobs/j3"))
    assert gateway.calls == 2


def test_permission_change_takes_effect_after_cache_ttl_only() -> None:
    store = MutableStore(make_client("jobs:read"))
    gateway = GatewayCache(store)
    before = gateway.invoke("Bearer tok", arn("GET", "/v1/platforms"))
    assert f"{BASE}/POST/v1/generation-jobs" in resources(before, "Deny")

    store.client = make_client("jobs:read", "jobs:create")  # 付与
    stale = gateway.invoke("Bearer tok", arn("POST", "/v1/generation-jobs"))
    assert f"{BASE}/POST/v1/generation-jobs" in resources(stale, "Deny")  # 最大 60 秒は古いまま

    gateway.now = 61
    fresh = gateway.invoke("Bearer tok", arn("POST", "/v1/generation-jobs"))
    assert f"{BASE}/POST/v1/generation-jobs" in resources(fresh, "Allow")


def test_new_credential_works_immediately_and_old_one_until_revoked() -> None:
    store = MutableStore(make_client("jobs:read", tokens=("old",)))
    gateway = GatewayCache(store)
    gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))

    store.client = make_client("jobs:read", tokens=("old", "new"))  # 再発行（旧は有効なまま）
    assert gateway.invoke("Bearer new", arn("GET", "/v1/platforms"))["principalId"] == "client-a"
    assert gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))["principalId"] == "client-a"

    store.client = make_client("jobs:read", tokens=("new",))  # 旧を失効
    gateway.now = 60
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))
    assert gateway.invoke("Bearer new", arn("GET", "/v1/platforms"))["principalId"] == "client-a"


def test_unauthorized_is_not_cached_so_new_registration_works_at_once() -> None:
    store = MutableStore(None)
    gateway = GatewayCache(store)
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer tok", arn())
    store.client = make_client("jobs:create")
    assert gateway.invoke("Bearer tok", arn())["principalId"] == "client-a"
