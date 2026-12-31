"""運用者向けの管理操作と authorizer の結合テスト（moto の DynamoDB）。

401 は authorize が ``Exception("Unauthorized")`` を送出する場合。操作ごとの許可はなく、
認証できればステージのすべての経路が Allow になる。キャッシュを使わない authorize 呼び出しなので、
失効は即時に反映される（本番ではオーソライザーのキャッシュ TTL 60 秒だけ遅れうる）。
"""

from __future__ import annotations

from typing import Any

import pytest

from message_api.api.authorizer import authorize
from message_api.app.client_admin import (
    register_client,
    reissue_credentials,
    revoke_credentials,
    set_limits,
)
from message_api.infra.api_client_store import DynamoApiClientStore
from tests.integration.test_api_client_store import store  # noqa: F401

BASE = "arn:aws:execute-api:ap-northeast-1:123456789012:api123/prod"
ARN = f"{BASE}/POST/v1/projects/p1/generation-jobs"
STAGE_RESOURCE = f"{BASE}/*"


def event(token: str | None, method_arn: str = ARN) -> dict[str, Any]:
    headers = {} if token is None else {"Authorization": f"Bearer {token}"}
    return {"type": "REQUEST", "methodArn": method_arn, "headers": headers}


def resources(response: dict[str, Any], effect: str) -> set[str]:
    out: set[str] = set()
    for statement in response["policyDocument"]["Statement"]:
        if statement["Effect"] == effect:
            out.update(statement["Resource"])
    return out


def test_register_reissue_revoke_flow(store: DynamoApiClientStore) -> None:  # noqa: F811
    # 登録直後から、すべての経路が Allow（操作ごとの許可はない）
    old = register_client(store, "client-a")
    for method_arn in (
        ARN,
        f"{BASE}/GET/v1/projects/p1/generation-jobs/j1",
        f"{BASE}/DELETE/v1/owners/o1",
    ):
        response = authorize(event(old, method_arn), store)
        assert resources(response, "Allow") == {STAGE_RESOURCE}
        assert resources(response, "Deny") == set()
        assert response["context"]["api_client_id"] == "client-a"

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
