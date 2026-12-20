"""運用者向け CLI（cdk/scripts/manage_clients.py）の結合テスト（moto の DynamoDB）。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import boto3
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cdk" / "scripts"))

import manage_clients  # noqa: E402

from message_api.domain.api_client import hash_token  # noqa: E402
from message_api.infra.api_client_store import DynamoApiClientStore  # noqa: E402
from tests.integration.test_api_client_store import store  # noqa: E402, F401


def _token_from(output: str) -> str:
    return next(line[len("token=") :] for line in output.splitlines() if line.startswith("token="))


def test_register_grant_set_limits_reissue_revoke(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,  # register は API キーも作る。Usage Plan のある moto の API Gateway を使う
    capsys: pytest.CaptureFixture[str],
) -> None:
    def run(*args: str) -> int:
        return manage_clients.main(["--env", "dev", *args], store=store, apigw=apigw)

    assert run("register", "--client-id", "rails-app") == 0
    out = capsys.readouterr().out
    token = _token_from(out)
    config = store.get_client("rails-app")
    assert config is not None
    assert f"usage_identifier_key={config.usage_identifier_key}" in out
    assert config.allowed_operations == frozenset()
    assert config.token_hashes == (hash_token(token),)

    assert run("grant", "--client-id", "rails-app", "--operations", "jobs:create", "jobs:read") == 0
    assert run("set-limits", "--client-id", "rails-app", "--daily-job-limit", "5000") == 0
    config = store.get_client("rails-app")
    assert config is not None
    assert config.allowed_operations == frozenset({"jobs:create", "jobs:read"})
    assert config.daily_job_limit == 5000

    capsys.readouterr()
    assert run("reissue", "--client-id", "rails-app") == 0
    new_token = _token_from(capsys.readouterr().out)
    assert run("revoke-token", "--client-id", "rails-app", "--token", token) == 0
    config = store.get_client("rails-app")
    assert config is not None
    assert config.token_hashes == (hash_token(new_token),)


def test_invalid_input_is_rejected_and_keeps_previous_values(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
) -> None:
    assert (
        manage_clients.main(
            ["--env", "dev", "register", "--client-id", "c1"], store=store, apigw=apigw
        )
        == 0
    )
    # 範囲外の保持期間は拒否し、それまでの値を保つ（要件 21.8）
    code = manage_clients.main(
        ["--env", "dev", "set-limits", "--client-id", "c1", "--retention-days", "0"], store=store
    )
    assert code == 2
    config = store.get_client("c1")
    assert config is not None
    assert config.retention_days == 365
    # 未登録の client_id、未知の操作名、未知の環境名
    assert (
        manage_clients.main(
            ["--env", "dev", "grant", "--client-id", "none", "--operations", "jobs:read"],
            store=store,
        )
        == 2
    )
    assert (
        manage_clients.main(
            ["--env", "dev", "grant", "--client-id", "c1", "--operations", "bogus"], store=store
        )
        == 2
    )
    assert manage_clients.main(["--env", "qa", "register", "--client-id", "c2"], store=store) == 2


# --- API キーの作成と Usage Plan への関連付け（moto の API Gateway） ---

PLAN_NAME = "message-api-dev"


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """moto の外で本物の AWS を呼ばないよう、ダミーの認証情報を置く。"""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "ap-northeast-1")


@pytest.fixture
def apigw(store: DynamoApiClientStore) -> Any:  # noqa: F811
    """store と同じ mock_aws の中で、Usage Plan message-api-dev だけがある API Gateway。"""
    client = boto3.client("apigateway", region_name="ap-northeast-1")
    client.create_usage_plan(name=PLAN_NAME)
    return client


def _plan_id(client: Any, name: str = PLAN_NAME) -> str:
    return next(p["id"] for p in client.get_usage_plans()["items"] if p["name"] == name)


def _keys(client: Any) -> list[dict[str, Any]]:
    return list(client.get_api_keys(includeValues=True)["items"])


def _plan_key_ids(client: Any, plan_id: str) -> list[str]:
    return [k["id"] for k in client.get_usage_plan_keys(usagePlanId=plan_id)["items"]]


def _usage_key(output: str) -> str:
    prefix = "usage_identifier_key="
    return next(line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix))


def test_register_creates_api_key_and_associates_it(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = manage_clients.main(
        ["--env", "dev", "register", "--client-id", "rails-app"], store=store, apigw=apigw
    )
    out = capsys.readouterr().out
    assert code == 0
    value = _usage_key(out)
    assert len(value) >= 20
    keys = _keys(apigw)
    assert [(k["name"], k["value"], k["enabled"]) for k in keys] == [
        ("message-api-dev-rails-app", value, True)
    ]
    assert _plan_key_ids(apigw, _plan_id(apigw)) == [keys[0]["id"]]
    # API キーの値は、register の出力の流量キーの行以外には出ない
    assert out.count(value) == 1


def test_register_is_idempotent_on_api_key_when_rerun_via_ensure(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        manage_clients.main(
            ["--env", "dev", "register", "--client-id", "c1"], store=store, apigw=apigw
        )
        == 0
    )
    capsys.readouterr()
    before = _keys(apigw)
    # 再実行（ensure-api-key）しても、キーも関連付けも増えない。値は表示しない
    for _ in range(2):
        assert (
            manage_clients.main(
                ["--env", "dev", "ensure-api-key", "--client-id", "c1"], store=store, apigw=apigw
            )
            == 0
        )
        out = capsys.readouterr().out
        assert before[0]["value"] not in out
        assert "変更しませんでした" in out
    assert _keys(apigw) == before
    assert _plan_key_ids(apigw, _plan_id(apigw)) == [before[0]["id"]]


def test_ensure_api_key_creates_for_existing_registration(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # API キーが無い登録済みの API_Client（API キー対応の前に register したもの）
    from message_api.app import client_admin

    client_admin.register_client(store, "old-client")
    config = store.get_client("old-client")
    assert config is not None
    assert _keys(apigw) == []
    code = manage_clients.main(
        ["--env", "dev", "ensure-api-key", "--client-id", "old-client"], store=store, apigw=apigw
    )
    out = capsys.readouterr().out
    assert code == 0
    assert config.usage_identifier_key not in out
    assert "token" not in out
    keys = _keys(apigw)
    assert [(k["name"], k["value"]) for k in keys] == [
        ("message-api-dev-old-client", config.usage_identifier_key)
    ]
    assert _plan_key_ids(apigw, _plan_id(apigw)) == [keys[0]["id"]]


def test_ensure_api_key_associates_existing_unassociated_key(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
) -> None:
    """途中で止まって、キーはあるが関連付けが無い場合は、関連付けだけを足す。"""
    from message_api.app import client_admin

    client_admin.register_client(store, "c1")
    config = store.get_client("c1")
    assert config is not None
    apigw.create_api_key(name="message-api-dev-c1", value=config.usage_identifier_key, enabled=True)
    code = manage_clients.main(
        ["--env", "dev", "ensure-api-key", "--client-id", "c1"], store=store, apigw=apigw
    )
    assert code == 0
    assert len(_keys(apigw)) == 1
    assert _plan_key_ids(apigw, _plan_id(apigw)) == [_keys(apigw)[0]["id"]]


def test_ensure_api_key_does_nothing_when_cdk_client_plan_already_has_the_key(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
) -> None:
    """CDK が EnvConfig.api_clients から作った API キーと重複させない。"""
    from message_api.app import client_admin

    client_admin.register_client(store, "vip")
    config = store.get_client("vip")
    assert config is not None
    client_plan = apigw.create_usage_plan(name="message-api-dev-vip")
    cdk_key = apigw.create_api_key(
        name="message-api-dev-vip", value=config.usage_identifier_key, enabled=True
    )
    apigw.create_usage_plan_key(
        usagePlanId=client_plan["id"], keyId=cdk_key["id"], keyType="API_KEY"
    )
    code = manage_clients.main(
        ["--env", "dev", "ensure-api-key", "--client-id", "vip"], store=store, apigw=apigw
    )
    assert code == 0
    assert [k["id"] for k in _keys(apigw)] == [cdk_key["id"]]
    assert _plan_key_ids(apigw, _plan_id(apigw)) == []  # 既定の Usage Plan には入れない
    assert _plan_key_ids(apigw, client_plan["id"]) == [cdk_key["id"]]


def test_missing_usage_plan_exits_2_and_registers_nothing(
    store: DynamoApiClientStore,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = boto3.client("apigateway", region_name="ap-northeast-1")  # Usage Plan が無い
    code = manage_clients.main(
        ["--env", "dev", "register", "--client-id", "c1"], store=store, apigw=empty
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "Usage Plan message-api-dev が見つかりません" in captured.err
    assert "token=" not in captured.out
    assert store.get_client("c1") is None
    # ensure-api-key も同じ。登録済みの API_Client でも終了コード 2
    from message_api.app import client_admin

    client_admin.register_client(store, "c2")
    code = manage_clients.main(
        ["--env", "dev", "ensure-api-key", "--client-id", "c2"], store=store, apigw=empty
    )
    assert code == 2
    assert "Usage Plan message-api-dev が見つかりません" in capsys.readouterr().err


def test_ensure_api_key_rejects_unregistered_client(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
) -> None:
    code = manage_clients.main(
        ["--env", "dev", "ensure-api-key", "--client-id", "none"], store=store, apigw=apigw
    )
    assert code == 2
    assert _keys(apigw) == []


def test_usage_plan_lookup_pages_through_all_plans(apigw: Any) -> None:  # noqa: F811
    for i in range(30):
        apigw.create_usage_plan(name=f"other-plan-{i:02d}")
    assert manage_clients.find_usage_plan_id(apigw, PLAN_NAME) == _plan_id(apigw)
    # 名前は完全一致。message-api-dev-vip のような接頭辞が同じ Usage Plan とは取り違えない
    apigw.create_usage_plan(name="message-api-dev-vip")
    assert manage_clients.find_usage_plan_id(apigw, PLAN_NAME) == _plan_id(apigw)


def test_short_usage_identifier_key_is_rejected_without_echoing_value(apigw: Any) -> None:  # noqa: F811
    with pytest.raises(ValueError) as info:
        manage_clients.ensure_api_key(apigw, "dev", "c1", "short-secret-value")
    assert "short-secret-value" not in str(info.value)
    assert _keys(apigw) == []


# --- 接続先 URL の表示（moto の CloudFormation） ---

_ENDPOINT = "https://abc123def4.execute-api.ap-northeast-1.amazonaws.com/dev"
_STACK_TEMPLATE = json.dumps(
    {
        "Resources": {"Q": {"Type": "AWS::SQS::Queue"}},
        "Outputs": {
            "RestApiEndpointABCD1234": {"Value": f"{_ENDPOINT}/"},
            "Other": {"Value": "x"},
        },
    }
)


@pytest.fixture
def cfn(store: DynamoApiClientStore) -> Any:  # noqa: F811
    """compute スタックがある moto の CloudFormation。出力の URL は末尾が / で終わる。"""
    client = boto3.client("cloudformation", region_name="ap-northeast-1")
    client.create_stack(StackName="message-api-dev-compute", TemplateBody=_STACK_TEMPLATE)
    return client


@pytest.fixture
def no_stack_cfn(store: DynamoApiClientStore) -> Any:  # noqa: F811
    return boto3.client("cloudformation", region_name="ap-northeast-1")


def test_register_prints_endpoint_url_with_token_in_handout(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
    cfn: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = manage_clients.main(
        ["--env", "dev", "register", "--client-id", "rails-app"], store=store, apigw=apigw, cfn=cfn
    )
    out = capsys.readouterr().out
    assert code == 0
    lines = out.splitlines()
    block = lines[lines.index("--- 利用者に渡す情報 ---") :]
    assert f"endpoint_url: {_ENDPOINT}" in block  # 末尾の / は付かない
    assert any(line.startswith("token=") for line in block)
    assert out.count("token=") == 1


def test_reissue_prints_endpoint_url(
    store: DynamoApiClientStore,  # noqa: F811
    cfn: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from message_api.app import client_admin

    client_admin.register_client(store, "c1")
    code = manage_clients.main(
        ["--env", "dev", "reissue", "--client-id", "c1"], store=store, cfn=cfn
    )
    out = capsys.readouterr().out
    assert code == 0
    assert f"endpoint_url: {_ENDPOINT}" in out.splitlines()
    assert out.count("token=") == 1


def test_endpoint_prints_only_the_url(
    cfn: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = manage_clients.main(["--env", "dev", "endpoint"], cfn=cfn)
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == f"{_ENDPOINT}\n"
    assert captured.err == ""


def test_register_continues_with_guidance_when_stack_is_missing(
    store: DynamoApiClientStore,  # noqa: F811
    apigw: Any,
    no_stack_cfn: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = manage_clients.main(
        ["--env", "dev", "register", "--client-id", "c1"],
        store=store,
        apigw=apigw,
        cfn=no_stack_cfn,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert store.get_client("c1") is not None
    assert "token=" in captured.out
    assert "endpoint_url" not in captured.out
    assert "接続先 URL を取得できませんでした" in captured.err
    assert "manage_clients.py --env dev endpoint" in captured.err


def test_endpoint_exits_2_when_stack_is_missing(
    no_stack_cfn: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = manage_clients.main(["--env", "dev", "endpoint"], cfn=no_stack_cfn)
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "接続先 URL を取得できませんでした" in captured.err
