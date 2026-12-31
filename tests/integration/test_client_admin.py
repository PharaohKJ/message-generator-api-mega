"""運用者向けの管理操作と authorizer の結合テスト（moto の DynamoDB）。

401 は authorize が ``Exception("Unauthorized")`` を送出する場合、403 は Deny を返す場合。
キャッシュを使わない authorize 呼び出しなので、権限変更と失効は即時に反映される
（本番ではオーソライザーのキャッシュ TTL 60 秒だけ遅れうる）。
"""

from __future__ import annotations

from typing import Any

import pytest

from message_api.api.authorizer import authorize
from message_api.app.client_admin import (
    grant_operations,
    register_client,
    reissue_credentials,
    revoke_credentials,
    revoke_operations,
    set_limits,
)
from message_api.infra.api_client_store import DynamoApiClientStore
from tests.integration.test_api_client_store import store  # noqa: F401

BASE = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod"
ARN = f"{BASE}/POST/v1/projects/*/generation-jobs"
JOBS_CREATE_RESOURCE = f"{BASE}/POST/v1/projects/*/generation-jobs"
JOBS_READ_RESOURCE = f"{BASE}/GET/v1/projects/*/generation-jobs/*"


def event(token: str | None, method_arn: str = ARN) -> dict[str, Any]:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return {"type": "REQUEST", "methodArn": method_arn, "headers": headers}


def resources(response: dict[str, Any], effect: str) -> set[str]:
    out: set[str] = set()
    for statement in response["policyDocument"]["Statement"]:
        if statement["Effect"] == effect:
            out.update(statement["Resource"])
    return out


def test_register_grant_reissue_revoke_flow(store: DynamoApiClientStore) -> None:  # noqa: F811
    # 登録直後は認証できるが、全操作が Deny（403 になる）
    old = register_client(store, "client-a")
    response = authorize(event(old), store)
    assert resources(response, "Allow") == set()
    assert JOBS_CREATE_RESOURCE in resources(response, "Deny")

    # 許可した操作だけ Allow
    grant_operations(store, "client-a", ["jobs:create", "jobs:read"])
    response = authorize(event(old), store)
    assert resources(response, "Allow") == {JOBS_CREATE_RESOURCE}
    read = authorize(event(old, f"{BASE}/GET/v1/projects/p1/generation-jobs/j1"), store)
    assert resources(read, "Allow") == {JOBS_READ_RESOURCE}
    other = authorize(event(old, f"{BASE}/DELETE/v1/owners/o1"), store)
    assert resources(other, "Allow") == set() and f"{BASE}/DELETE/v1/owners/*" in resources(
        other, "Deny"
    )

    # 許可の取り消しは即時に反映される
    revoke_operations(store, "client-a", ["jobs:read"])
    assert resources(authorize(event(old), store), "Allow") == {JOBS_CREATE_RESOURCE}
    after = authorize(event(old, f"{BASE}/GET/v1/projects/p1/generation-jobs/j1"), store)
    assert resources(after, "Allow") == set()

    # 再発行で新旧とも認証できる
    new = reissue_credentials(store, "client-a")
    assert authorize(event(old), store)["principalId"] == "client-a"
    assert authorize(event(new), store)["principalId"] == "client-a"

    # 旧を失効させると旧だけ 401
    revoke_credentials(store, "client-a", old)
    with pytest.raises(Exception, match="Unauthorized"):
        authorize(event(old), store)
    assert authorize(event(new), store)["principalId"] == "client-a"


def test_missing_invalid_and_unregistered_tokens_are_unauthorized(
    store: DynamoApiClientStore,  # noqa: F811
) -> None:
    register_client(store, "client-a")
    for bad in (None, "", "unregistered-token"):
        with pytest.raises(Exception, match="Unauthorized"):
            authorize(event(bad), store)
    bad_event = event("x")
    bad_event["headers"] = {"Authorization": "Basic abc"}
    with pytest.raises(Exception, match="Unauthorized"):
        authorize(bad_event, store)


def test_set_limits_rejects_out_of_range_and_keeps_values(
    store: DynamoApiClientStore,  # noqa: F811
) -> None:
    token = register_client(store, "client-a")
    set_limits(store, "client-a", retention_days=30, rate_limit_per_second=5, daily_job_limit=50)
    for kwargs in (
        {"retention_days": 3_651},
        {"rate_limit_per_second": 0},
        {"daily_job_limit": 1_000_001},
    ):
        with pytest.raises(ValueError):
            set_limits(store, "client-a", **kwargs)
    client = store.get_client("client-a")
    assert client is not None
    assert (client.retention_days, client.rate_limit_per_second, client.daily_job_limit) == (
        30,
        5,
        50,
    )
    # 設定の更新でトークンは消えない
    assert authorize(event(token), store)["principalId"] == "client-a"


def test_duplicate_registration_keeps_existing_token(
    store: DynamoApiClientStore,  # noqa: F811
) -> None:
    token = register_client(store, "client-a")
    with pytest.raises(ValueError):
        register_client(store, "client-a")
    assert authorize(event(token), store)["principalId"] == "client-a"
