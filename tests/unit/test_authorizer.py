"""オーソライザーのテスト（ストアはフェイク）。"""

from __future__ import annotations

from typing import Any

import pytest

from message_api.api.authorizer import authorize, extract_token
from message_api.domain.api_client import ROUTES, ApiClientConfig, hash_token

ARN = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod/POST/v1/generation-jobs"
BASE = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod"


class FakeStore:
    def __init__(self, *clients: ApiClientConfig) -> None:
        self._clients = clients

    def get_by_token_hash(self, token_hash: str) -> ApiClientConfig | None:
        for client in self._clients:
            if token_hash in client.token_hashes:
                return client
        return None


def make_event(authorization: str | None) -> dict[str, Any]:
    headers = {} if authorization is None else {"authorization": authorization}
    return {"type": "REQUEST", "methodArn": ARN, "headers": headers}


CLIENT = ApiClientConfig(
    "client-a",
    allowed_operations=frozenset({"jobs:create", "jobs:read"}),
    retention_days=90,
    daily_job_limit=500,
    usage_identifier_key="usage-key-a",
    token_hashes=(hash_token("old"), hash_token("new")),
)


def statements(response: dict[str, Any], effect: str) -> list[str]:
    return [
        r
        for s in response["policyDocument"]["Statement"]
        if s["Effect"] == effect
        for r in s["Resource"]
    ]


@pytest.mark.parametrize("header", [None, "", "Bearer", "Basic abc", "Bearer a b"])
def test_missing_or_malformed_header_is_unauthorized(header: str | None) -> None:
    with pytest.raises(Exception, match="Unauthorized"):
        authorize(make_event(header), FakeStore(CLIENT))


def test_unknown_token_is_unauthorized() -> None:
    with pytest.raises(Exception, match="Unauthorized"):
        authorize(make_event("Bearer nope"), FakeStore(CLIENT))


def test_revoked_token_is_unauthorized() -> None:
    revoked = ApiClientConfig("client-a", token_hashes=(hash_token("new"),))
    with pytest.raises(Exception, match="Unauthorized"):
        authorize(make_event("Bearer old"), FakeStore(revoked))


def test_old_and_new_tokens_both_work() -> None:
    for token in ("old", "new"):
        response = authorize(make_event(f"Bearer {token}"), FakeStore(CLIENT))
        assert response["principalId"] == "client-a"


def test_header_name_and_scheme_are_case_insensitive() -> None:
    assert extract_token({"headers": {"Authorization": "bearer tok"}}) == "tok"


def test_policy_allows_permitted_and_denies_others() -> None:
    response = authorize(make_event("Bearer new"), FakeStore(CLIENT))
    allowed = statements(response, "Allow")
    denied = statements(response, "Deny")
    assert f"{BASE}/POST/v1/generation-jobs" in allowed
    assert f"{BASE}/GET/v1/generation-jobs/*" in allowed
    assert f"{BASE}/DELETE/v1/owners/*" in denied
    assert f"{BASE}/POST/v1/generation-jobs/*/regenerations" in denied
    assert not set(allowed) & set(denied)


def test_client_with_no_permission_gets_only_deny() -> None:
    client = ApiClientConfig("c", token_hashes=(hash_token("t"),))
    response = authorize(make_event("Bearer t"), FakeStore(client))
    assert statements(response, "Allow") == []
    assert len(statements(response, "Deny")) == len(ROUTES)


def test_context_and_usage_identifier_key() -> None:
    response = authorize(make_event("Bearer new"), FakeStore(CLIENT))
    assert response["usageIdentifierKey"] == "usage-key-a"
    assert response["context"] == {
        "api_client_id": "client-a",
        "allowed_operations": "jobs:create,jobs:read",
        "retention_days": 90,
        "daily_job_limit": 500,
    }
