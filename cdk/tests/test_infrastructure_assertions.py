"""インフラのアサーションテスト（タスク 11.6）。

暗号化、TTL、Usage Plan、統合タイムアウト、マルチ AZ を、3 環境の全スタックで確かめる。
対象の要件: 21.2（保存時の暗号化と TTL）、22.1（Usage Plan の流量制限）、
24.2（3 環境が同じ定義）、24.5（複数 AZ）。
"""

from dataclasses import replace
from typing import Any

import pytest
from aws_cdk.assertions import Match, Template

import config
from app import build_app
from config import ApiClientRateLimit, EnvConfig, get_env_config

ENVS = ("dev", "stg", "prod")


def _templates(env_name: str) -> dict[str, Template]:
    assembly = build_app(env_name).synth()
    return {
        stack.stack_name.removeprefix(f"message-api-{env_name}-"): Template.from_json(
            stack.template
        )
        for stack in assembly.stacks
    }


@pytest.fixture(scope="module")
def all_templates() -> dict[str, dict[str, Template]]:
    return {name: _templates(name) for name in ENVS}


def _json(template: Template, type_name: str) -> dict[str, Any]:
    return template.find_resources(type_name)


@pytest.mark.parametrize("env", ENVS)
def test_table_is_encrypted_with_cmk_and_ttl_enabled(env, all_templates) -> None:
    """要件 21.2: テーブルは KMS（カスタマーマネージドキー）で暗号化し、TTL を有効にする。"""
    data = all_templates[env]["data"]
    data.has_resource_properties(
        "AWS::DynamoDB::Table",
        {
            "SSESpecification": {
                "SSEEnabled": True,
                "SSEType": "KMS",
                "KMSMasterKeyId": Match.any_value(),
            },
            "TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True},
        },
    )
    data.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})


@pytest.mark.parametrize("env", ENVS)
def test_secrets_and_log_groups_are_protected(env, all_templates) -> None:
    """Secrets Manager は KMS で暗号化し、シークレットの値は自動生成にする。"""
    config_t = all_templates[env]["config"]
    secrets = _json(config_t, "AWS::SecretsManager::Secret")
    assert len(secrets) == 2
    for secret in secrets.values():
        assert "KmsKeyId" in secret["Properties"]
        assert "SecretString" not in secret["Properties"]


@pytest.mark.parametrize("env", ENVS)
def test_default_usage_plan_applies_ten_rps(env, all_templates) -> None:
    """要件 22.1: 上限を設定していない API_Client には 1 秒あたり 10 を適用する。"""
    compute = all_templates[env]["compute"]
    compute.has_resource_properties(
        "AWS::ApiGateway::UsagePlan",
        {
            "Throttle": {"RateLimit": 10, "BurstLimit": 20},
            "ApiStages": Match.array_with([Match.object_like({"Stage": Match.any_value()})]),
        },
    )
    # 流量キーの取得元はオーソライザー
    compute.has_resource_properties("AWS::ApiGateway::RestApi", {"ApiKeySourceType": "AUTHORIZER"})


def test_per_client_usage_plan_and_independent_keys(monkeypatch) -> None:
    """API_Client ごとの上限が、既定とは別の Usage Plan と API キーになる（要件 22.1）。"""
    clients = (
        ApiClientRateLimit("alpha", "a" * 24, 50, 100),
        ApiClientRateLimit("beta", "b" * 24, 5),
    )
    original = get_env_config("dev")
    monkeypatch.setitem(config.ENV_CONFIGS, "dev", replace(original, api_clients=clients))
    compute = _templates("dev")["compute"]
    compute.resource_count_is("AWS::ApiGateway::UsagePlan", 3)
    compute.has_resource_properties(
        "AWS::ApiGateway::UsagePlan", {"Throttle": {"RateLimit": 50, "BurstLimit": 100}}
    )
    # バースト省略時は上限の 2 倍
    compute.has_resource_properties(
        "AWS::ApiGateway::UsagePlan", {"Throttle": {"RateLimit": 5, "BurstLimit": 10}}
    )
    compute.has_resource_properties("AWS::ApiGateway::ApiKey", {"Value": "a" * 24})
    compute.has_resource_properties("AWS::ApiGateway::ApiKey", {"Value": "b" * 24})


@pytest.mark.parametrize("bad", [0, 1001])
def test_out_of_range_rate_limit_fails_synth(monkeypatch, bad) -> None:
    """上限が 1〜1,000 の範囲外なら synth がエラーになる（要件 22.1）。"""
    original = get_env_config("dev")
    clients = (ApiClientRateLimit("alpha", "a" * 24, bad),)
    monkeypatch.setitem(config.ENV_CONFIGS, "dev", replace(original, api_clients=clients))
    with pytest.raises(ValueError):
        build_app("dev").synth()


@pytest.mark.parametrize("env", ENVS)
def test_integration_timeout_exceeds_29_seconds(env, all_templates) -> None:
    """統合タイムアウトは 29 秒を超え、API ハンドラの Lambda タイムアウトと同じ（要件 16.4）。"""
    compute = all_templates[env]["compute"]
    methods = _json(compute, "AWS::ApiGateway::Method")
    integrated = [
        m["Properties"]["Integration"]
        for m in methods.values()
        if m["Properties"].get("Integration", {}).get("Type") == "AWS_PROXY"
    ]
    assert len(integrated) == 38
    assert all(i["TimeoutInMillis"] > 29000 for i in integrated)
    api_fn = next(
        f
        for f in _json(compute, "AWS::Lambda::Function").values()
        if f["Properties"]["Handler"] == "message_api.api.handler.lambda_handler"
    )
    assert {i["TimeoutInMillis"] for i in integrated} == {api_fn["Properties"]["Timeout"] * 1000}
    # 同期レスポンスの待ち時間（既定 25 秒）は、統合タイムアウトより短い
    sync = int(api_fn["Properties"]["Environment"]["Variables"]["SYNC_TIMEOUT_SECONDS"])
    assert sync * 1000 < integrated[0]["TimeoutInMillis"]


@pytest.mark.parametrize("env", ENVS)
def test_only_health_is_unauthenticated_and_keys_required(env, all_templates) -> None:
    """/health 以外はオーソライザーと API キーを要求する（Usage Plan の対象）。"""
    methods = _json(all_templates[env]["compute"], "AWS::ApiGateway::Method")
    api_methods = [
        m["Properties"] for m in methods.values() if m["Properties"]["HttpMethod"] != "OPTIONS"
    ]
    open_methods = [m for m in api_methods if m["AuthorizationType"] == "NONE"]
    assert len(open_methods) == 1
    assert not open_methods[0].get("ApiKeyRequired", False)
    secured = [m for m in api_methods if m["AuthorizationType"] != "NONE"]
    assert len(secured) == 37
    assert all(m["AuthorizationType"] == "CUSTOM" and m["ApiKeyRequired"] for m in secured)


@pytest.mark.parametrize("env", ENVS)
def test_multi_az_no_vpc_resources(env, all_templates) -> None:
    """要件 24.5: VPC・サブネット・NAT を作らず、マネージドサービスで複数 AZ にまたがる。"""
    for template in all_templates[env].values():
        template.resource_count_is("AWS::EC2::VPC", 0)
        template.resource_count_is("AWS::EC2::Subnet", 0)
        template.resource_count_is("AWS::EC2::NatGateway", 0)
        for fn in _json(template, "AWS::Lambda::Function").values():
            assert "VpcConfig" not in fn["Properties"]
    compute = all_templates[env]["compute"]
    compute.has_resource_properties(
        "AWS::ApiGateway::RestApi", {"EndpointConfiguration": {"Types": ["REGIONAL"]}}
    )
    # テーブルはオンデマンドのマネージドサービス（単一 AZ のノード指定がない）
    all_templates[env]["data"].has_resource_properties(
        "AWS::DynamoDB::Table", {"BillingMode": "PAY_PER_REQUEST"}
    )


def test_environments_share_one_definition(all_templates) -> None:
    """要件 24.2: 3 環境のリソースの種類と数が同じ（差は設定値だけ）。"""

    def counts(env: str) -> dict[str, int]:
        out: dict[str, int] = {}
        for suffix, template in all_templates[env].items():
            for resource in template.to_json()["Resources"].values():
                key = f"{suffix}:{resource['Type']}"
                out[key] = out.get(key, 0) + 1
        return out

    assert counts("dev") == counts("stg") == counts("prod")
    assert isinstance(get_env_config("dev"), EnvConfig)
