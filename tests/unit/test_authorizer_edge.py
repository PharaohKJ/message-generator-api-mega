"""オーソライザーの例・エッジのテスト（認証・権限・流量キー・反映の遅れ）。

Validates: Requirements 1.2, 1.4, 1.9, 1.10
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from message_api.api.authorizer import (
    _called_route,
    _matching_pattern,
    authorize,
    build_policy,
    extract_token,
)
from message_api.domain.api_client import (
    ALL_OPERATIONS,
    ROUTES,
    ApiClientConfig,
    hash_token,
    operation_for,
)

BASE = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod"


def arn(method: str = "POST", path: str = "/v1/projects/p1/generation-jobs") -> str:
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


def sample_path(pattern: str) -> str:
    return re.sub(r"\{[^/}]+\}", "id1", pattern)


def iam_allows(policy: dict[str, Any], method_arn: str) -> bool:
    """IAM の評価の模擬。``*`` は ``/`` もまたぐ。明示的な Deny が優先し、Allow がなければ拒否。"""

    def hit(effect: str) -> bool:
        return any(
            re.fullmatch(".*".join(re.escape(part) for part in r.split("*")), method_arn)
            for s in policy["Statement"]
            if s["Effect"] == effect
            for r in s["Resource"]
        )

    return hit("Allow") and not hit("Deny")


@pytest.mark.parametrize("operation", sorted(ALL_OPERATIONS))
def test_each_single_permission_allows_exactly_its_own_routes(operation: str) -> None:
    """どの経路も、その操作だけを許可した Client では、その操作の経路だけが通る（両方向）。"""
    client = make_client(operation)
    for method, pattern, route_operation in ROUTES:
        method_arn = arn(method, sample_path(pattern))
        policy = authorize(event("Bearer tok", method_arn), MutableStore(client))["policyDocument"]
        assert iam_allows(policy, method_arn) is (route_operation == operation), (method, pattern)


def test_all_permissions_allow_every_route_and_none_allows_nothing() -> None:
    everything = make_client(*ALL_OPERATIONS)
    nothing = make_client()
    for method, pattern, _ in ROUTES:
        method_arn = arn(method, sample_path(pattern))
        allowed = authorize(event("Bearer tok", method_arn), MutableStore(everything))
        denied = authorize(event("Bearer tok", method_arn), MutableStore(nothing))
        assert iam_allows(allowed["policyDocument"], method_arn)
        assert not iam_allows(denied["policyDocument"], method_arn)
        assert {s["Effect"] for s in denied["policyDocument"]["Statement"]} == {"Deny"}


def test_partial_permissions_pass_nested_operations_and_block_the_rest() -> None:
    """info だけを許可した Client は info を通し、上位の projects と events は拒否される。

    全経路をまとめた Deny では、``GET /v1/projects/*`` の Deny が info の経路にも一致して
    しまい、info を許可されていても 403 になった。
    """
    client = make_client("info:read", "documents:read", "events:read")
    cases = {
        ("GET", "/v1/projects/p1/info/会場"): True,
        ("GET", "/v1/projects/p1/info/events"): True,  # key が別の経路の末尾と同じでも通る
        ("GET", "/v1/projects/p1/events/e1/info"): True,
        ("GET", "/v1/projects/p1/documents/d1"): True,
        ("GET", "/v1/projects/p1/events/e1"): True,
        ("GET", "/v1/projects/p1"): False,
        ("GET", "/v1/projects"): False,
        ("PUT", "/v1/projects/p1/info/会場"): False,
        ("DELETE", "/v1/projects/p1/events/e1/info/k"): False,
        ("POST", "/v1/projects/p1/documents"): False,
        ("POST", "/v1/projects/p1/generation-jobs"): False,
    }
    for (method, path), expected in cases.items():
        method_arn = arn(method, path)
        policy = authorize(event("Bearer tok", method_arn), MutableStore(client))["policyDocument"]
        assert iam_allows(policy, method_arn) is expected, (method, path)


def test_broad_permission_does_not_open_narrower_routes_under_it() -> None:
    client = make_client("projects:read", "projects:write")
    for path, expected in (
        ("/v1/projects/p1", True),
        ("/v1/projects/p1/info/k", False),
        ("/v1/projects/p1/events/e1/documents/d1", False),
        ("/v1/projects/p1/candidates", False),
    ):
        method_arn = arn("GET", path)
        policy = authorize(event("Bearer tok", method_arn), MutableStore(client))["policyDocument"]
        assert iam_allows(policy, method_arn) is expected, path


def test_policy_covers_only_the_called_route_template() -> None:
    """ポリシーは、呼ばれた経路のテンプレート 1 つだけ。共有されても他の経路は通らない。"""
    store = MutableStore(make_client("jobs:create"))
    first = authorize(event("Bearer tok", arn("POST", "/v1/projects/p1/generation-jobs")), store)
    assert resources(first, "Allow") == {f"{BASE}/POST/v1/projects/*/generation-jobs"}
    assert iam_allows(first["policyDocument"], arn("POST", "/v1/projects/p2/generation-jobs"))
    assert not iam_allows(first["policyDocument"], arn("DELETE", "/v1/owners/o-1"))
    assert not iam_allows(first["policyDocument"], arn("GET", "/v1/projects/p1/candidates"))


def test_unknown_route_is_denied_with_the_method_arn_itself() -> None:
    method_arn = arn("GET", "/v1/unknown/thing")
    response = authorize(
        event("Bearer tok", method_arn), MutableStore(make_client(*ALL_OPERATIONS))
    )
    assert resources(response, "Allow") == set()
    assert resources(response, "Deny") == {method_arn}


def test_policy_resources_use_base_arn_of_method_arn() -> None:
    client = make_client("platforms:read")
    other = "arn:aws:execute-api:us-east-1:111122223333:abc/stage1/GET/v1/platforms"
    policy = build_policy(client, other)
    for statement in policy["Statement"]:
        assert all(
            r.startswith("arn:aws:execute-api:us-east-1:111122223333:abc/stage1/")
            for r in statement["Resource"]
        )


def test_policy_size_is_small_for_every_route_and_operation_set() -> None:
    """許可・拒否とも、応答の上限（8 KB）に対して 6 KB 以下。"""
    import json

    for client in (make_client(*ALL_OPERATIONS), make_client()):
        for method, pattern, _ in ROUTES:
            policy = build_policy(client, arn(method, sample_path(pattern)))
            assert len(json.dumps(policy).encode()) <= 6 * 1024


def test_routes_are_the_37_operations() -> None:
    assert len(ROUTES) == 37
    assert len({(m, p) for m, p, _ in ROUTES}) == 37


def test_health_is_not_in_policy_and_has_no_operation() -> None:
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
    assert len(resources(response, "Deny")) == 1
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
        for m, p in (("GET", "/v1/platforms"), ("POST", "/v1/projects/p1/generation-jobs"))
    }
    assert keys == {"key-a"}
    assert authorize(event("Bearer t3"), store)["usageIdentifierKey"] == "key-b"


def test_context_values_have_types_api_gateway_accepts() -> None:
    response = authorize(event("Bearer tok"), MutableStore(make_client("jobs:read", "jobs:create")))
    assert all(isinstance(v, str | int | bool) for v in response["context"].values())
    # 操作の並びは決まった順序（キャッシュの結果が実行ごとに変わらない）
    assert response["context"]["allowed_operations"] == "jobs:create,jobs:read"


# --- 失効・権限変更の反映の遅れ（要件 1.9） --------------------------------------


def _route_key(method_arn: str) -> str:
    _, method, path = _called_route(method_arn)
    matched = _matching_pattern(method or "", path)
    return f"{method} {matched[0] if matched else path}"


class GatewayCache:
    """API Gateway のオーソライザーのキャッシュ（Authorization と経路がキー）の模擬。"""

    def __init__(self, store: MutableStore, ttl: float = 60.0) -> None:
        self.store = store
        self.ttl = ttl
        self.now = 0.0
        self._entries: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self.calls = 0

    def invoke(self, authorization: str, method_arn: str) -> dict[str, Any]:
        key = (authorization, _route_key(method_arn))
        cached = self._entries.get(key)
        if cached and self.now - cached[0] < self.ttl:
            return cached[1]
        self.calls += 1
        response = authorize(event(authorization, method_arn), self.store)  # 401 は例外のまま伝わる
        self._entries[key] = (self.now, response)
        return response


def test_revocation_takes_effect_after_cache_ttl_only() -> None:
    store = MutableStore(make_client("jobs:read"))
    gateway = GatewayCache(store)
    assert (
        gateway.invoke("Bearer tok", arn("GET", "/v1/projects/p1/generation-jobs/j1"))[
            "principalId"
        ]
        == "client-a"
    )

    store.client = make_client("jobs:read", tokens=())  # 失効
    gateway.now = 59
    assert (
        gateway.invoke("Bearer tok", arn("GET", "/v1/projects/p1/generation-jobs/j2"))[
            "principalId"
        ]
        == "client-a"
    )
    assert gateway.calls == 1

    gateway.now = 60
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer tok", arn("GET", "/v1/projects/p1/generation-jobs/j3"))
    assert gateway.calls == 2


def test_permission_change_takes_effect_after_cache_ttl_only() -> None:
    store = MutableStore(make_client("jobs:read"))
    gateway = GatewayCache(store)
    before = gateway.invoke("Bearer tok", arn("POST", "/v1/projects/p1/generation-jobs"))
    assert f"{BASE}/POST/v1/projects/*/generation-jobs" in resources(before, "Deny")

    store.client = make_client("jobs:read", "jobs:create")  # 付与
    stale = gateway.invoke("Bearer tok", arn("POST", "/v1/projects/p1/generation-jobs"))
    assert f"{BASE}/POST/v1/projects/*/generation-jobs" in resources(
        stale, "Deny"
    )  # 最大 60 秒は古いまま

    gateway.now = 61
    fresh = gateway.invoke("Bearer tok", arn("POST", "/v1/projects/p1/generation-jobs"))
    assert f"{BASE}/POST/v1/projects/*/generation-jobs" in resources(fresh, "Allow")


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
