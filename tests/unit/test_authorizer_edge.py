"""オーソライザーの例・エッジのテスト（認証・すべての経路の許可・流量キー・反映の遅れ）。

Validates: Requirements 1.1, 1.2, 1.9
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from message_api.api.authorizer import authorize, build_policy, extract_token
from message_api.domain.api_client import ROUTES, ApiClientConfig, hash_token, operation_for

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


def make_client(tokens: tuple[str, ...] = ("tok",), key: str = "k") -> ApiClientConfig:
    return ApiClientConfig(
        "client-a",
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
        authorize(event(header), MutableStore(make_client()))


def test_event_without_headers_key_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize({"methodArn": arn()}, MutableStore(make_client()))


def test_headers_none_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize({"methodArn": arn(), "headers": None}, MutableStore(make_client()))


def test_token_that_only_differs_in_case_is_unauthorized() -> None:
    with pytest.raises(Exception, match="^Unauthorized$"):
        authorize(event("Bearer TOK"), MutableStore(make_client()))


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


# --- すべての経路の許可（要件 1.2） --------------------------------------------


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


def test_authenticated_client_is_allowed_every_route() -> None:
    """操作ごとの許可はない。認証できた API_Client は、どの経路も呼べる（新規登録の直後も同じ）。"""
    client = ApiClientConfig("fresh", token_hashes=(hash_token("tok"),), usage_identifier_key="kk")
    for method, pattern, _ in ROUTES:
        method_arn = arn(method, sample_path(pattern))
        response = authorize(event("Bearer tok", method_arn), MutableStore(client))
        assert iam_allows(response["policyDocument"], method_arn), (method, pattern)
        assert {s["Effect"] for s in response["policyDocument"]["Statement"]} == {"Allow"}


def test_policy_from_one_route_allows_every_other_route() -> None:
    """キャッシュはトークンごと（IdentitySource は Authorization ヘッダだけ）なので、ある経路で
    返したポリシーが、ほかのすべての経路にも使われる。どの経路でも許可になる。"""
    first = authorize(event("Bearer tok", arn("GET", "/v1/platforms")), MutableStore(make_client()))
    assert resources(first, "Allow") == {f"{BASE}/*"}
    for method, pattern, _ in ROUTES:
        assert iam_allows(first["policyDocument"], arn(method, sample_path(pattern)))


def test_policy_does_not_cover_other_stages_or_apis() -> None:
    policy = build_policy(arn("GET", "/v1/platforms"))
    other_stage = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/dev/GET/v1/platforms"
    other_api = "arn:aws:execute-api:ap-northeast-1:123456789012:api999/prod/GET/v1/platforms"
    assert not iam_allows(policy, other_stage)
    assert not iam_allows(policy, other_api)


def test_policy_resources_use_stage_arn_of_method_arn() -> None:
    other = "arn:aws:execute-api:us-east-1:111122223333:abc/stage1/GET/v1/platforms"
    policy = build_policy(other)
    assert [r for s in policy["Statement"] for r in s["Resource"]] == [
        "arn:aws:execute-api:us-east-1:111122223333:abc/stage1/*"
    ]


def test_policy_size_is_small() -> None:
    """応答の上限（8 KB）に対して十分に小さい。"""
    import json

    for method, pattern, _ in ROUTES:
        policy = build_policy(arn(method, sample_path(pattern)))
        assert len(json.dumps(policy).encode()) <= 1024


def test_routes_are_the_37_operations() -> None:
    assert len(ROUTES) == 37
    assert len({(m, p) for m, p, _ in ROUTES}) == 37


def test_health_is_not_in_policy_and_has_no_operation() -> None:
    assert operation_for("GET", "/health") is None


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


def test_context_values_have_types_api_gateway_accepts_and_do_not_depend_on_route() -> None:
    store = MutableStore(make_client())
    contexts = [
        authorize(event("Bearer tok", arn(m, p)), store)["context"]
        for m, p in (("GET", "/v1/platforms"), ("DELETE", "/v1/owners/o1"))
    ]
    assert contexts[0] == contexts[1]
    assert set(contexts[0]) == {"api_client_id", "retention_days", "daily_job_limit"}
    assert all(isinstance(v, str | int | bool) for v in contexts[0].values())


# --- 失効の反映の遅れ（要件 1.9） ------------------------------------------------


class GatewayCache:
    """API Gateway のオーソライザーのキャッシュ（Authorization ヘッダがキー）の模擬。"""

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
    store = MutableStore(make_client())
    gateway = GatewayCache(store)
    first = gateway.invoke("Bearer tok", arn("GET", "/v1/projects/p1/generation-jobs/j1"))
    assert first["principalId"] == "client-a"
    store.client = make_client(tokens=())  # 失効
    gateway.now = 59
    # 別の経路でも、トークンのキャッシュが使われる（ポリシーはすべての経路を許可する）
    cached = gateway.invoke("Bearer tok", arn("DELETE", "/v1/projects/p1/events/e1"))
    assert cached["principalId"] == "client-a"
    assert iam_allows(cached["policyDocument"], arn("DELETE", "/v1/projects/p1/events/e1"))
    assert gateway.calls == 1
    gateway.now = 60
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer tok", arn("GET", "/v1/projects/p1/generation-jobs/j3"))
    assert gateway.calls == 2


def test_new_credential_works_immediately_and_old_one_until_revoked() -> None:
    store = MutableStore(make_client(tokens=("old",)))
    gateway = GatewayCache(store)
    gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))
    store.client = make_client(tokens=("old", "new"))  # 再発行（旧は有効なまま）
    assert gateway.invoke("Bearer new", arn("GET", "/v1/platforms"))["principalId"] == "client-a"
    assert gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))["principalId"] == "client-a"
    store.client = make_client(tokens=("new",))  # 旧を失効
    gateway.now = 60
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer old", arn("GET", "/v1/platforms"))
    assert gateway.invoke("Bearer new", arn("GET", "/v1/platforms"))["principalId"] == "client-a"


def test_unauthorized_is_not_cached_so_new_registration_works_at_once() -> None:
    store = MutableStore(None)
    gateway = GatewayCache(store)
    with pytest.raises(Exception, match="^Unauthorized$"):
        gateway.invoke("Bearer tok", arn())
    store.client = make_client()
    assert gateway.invoke("Bearer tok", arn())["principalId"] == "client-a"
