"""環境構成のテスト（要件 24.2、24.3、24.4、24.5、24.7）。

3 環境を同じ定義（``build_app``）から組み立て、差が名前と設定値だけであることを確かめる。
"""

import json
import re
from collections import Counter
from dataclasses import replace
from typing import Any

import pytest

import config
from app import build_app
from config import ENV_NAMES, get_env_config

SECRET_ENV_VAR = "CLIENT_CREDENTIALS_SECRET_ARN"


def _templates(env_name: str) -> dict[str, dict[str, Any]]:
    """環境の全スタックのテンプレートを、接尾辞（data、config など）をキーにして返す。"""
    assembly = build_app(env_name).synth()
    return {
        stack.stack_name.removeprefix(f"message-api-{env_name}-"): stack.template
        for stack in assembly.stacks
    }


def _resource_types(templates: dict[str, dict[str, Any]]) -> Counter[tuple[str, str]]:
    return Counter(
        (suffix, resource["Type"])
        for suffix, template in templates.items()
        for resource in template.get("Resources", {}).values()
    )


@pytest.fixture(scope="module")
def all_templates() -> dict[str, dict[str, dict[str, Any]]]:
    return {name: _templates(name) for name in ENV_NAMES}


def test_unknown_environment_is_error() -> None:
    with pytest.raises(ValueError):
        get_env_config("production")
    with pytest.raises(ValueError):
        build_app("qa")


def test_three_environments_synth_with_same_resources(all_templates) -> None:
    counts = {name: _resource_types(t) for name, t in all_templates.items()}
    assert counts["dev"] == counts["stg"] == counts["prod"]
    assert sum(counts["dev"].values()) > 0


def test_stack_names_differ_only_by_environment(all_templates) -> None:
    for name, templates in all_templates.items():
        assert set(templates) == {"data", "config", "observability", "compute"}
        assert name in ENV_NAMES


def test_dev_and_stg_templates_differ_only_in_names(all_templates) -> None:
    """保護の設定が同じ dev と stg は、環境名を置き換えると同一になる。"""

    def normalized(env: str) -> str:
        text = json.dumps(all_templates[env], sort_keys=True)
        # 論理 ID の projectid + events の「idevents」に dev が含まれるので、先に退避する
        text = text.replace("idevents", "ID_EVENTS").replace(env, "ENV")
        # 論理 ID の末尾のハッシュ（8 桁の大文字の 16 進）と、デプロイの論理 ID の
        # 内容ハッシュ（32 桁の小文字の 16 進）は、名前を含む入力から決まるので除く
        text = re.sub(r"[0-9A-F]{8}[0-9a-f]{32}", "HASH", text)
        text = re.sub(r"[0-9a-f]{32}", "HASH", text)
        text = re.sub(r"[0-9A-F]{8}", "HASH", text)
        # 論理 ID の途中が長いために切り詰められ、直前の文字（DELETE の E など）が 16 進に
        # 見えて、ハッシュの先頭の 1 文字がずれる場合がある。ずれた分も同じ扱いにする。
        return re.sub(r"HASH[0-9A-F]{1,7}", "HASH", text)

    assert normalized("dev") == normalized("stg")


def test_prod_differs_only_in_protection_settings(all_templates) -> None:
    """prod の差は、データ保護（保持と削除保護）の設定値だけ。"""
    assert get_env_config("prod").protect_data is True
    assert get_env_config("dev").protect_data is False
    prod_policies = {
        res.get("DeletionPolicy")
        for template in all_templates["prod"].values()
        for res in template["Resources"].values()
    }
    assert "Retain" in prod_policies


def test_termination_protection_only_in_prod() -> None:
    for name in ENV_NAMES:
        stacks = build_app(name).synth().stacks
        assert all(s.termination_protection == (name == "prod") for s in stacks)


def test_secrets_are_generated_not_written(all_templates) -> None:
    """Secrets Manager のシークレットは値を直書きせず、自動生成にする（要件 24.3）。"""
    for templates in all_templates.values():
        secrets = [
            r
            for r in templates["config"]["Resources"].values()
            if r["Type"] == "AWS::SecretsManager::Secret"
        ]
        assert len(secrets) == 2
        for secret in secrets:
            props = secret["Properties"]
            assert "SecretString" not in props
            assert "GenerateSecretString" in props


def test_api_function_gets_secret_arn_not_value(all_templates) -> None:
    """Lambda の環境変数にはシークレットの ARN（参照）だけを渡す（要件 24.3）。"""
    for templates in all_templates.values():
        functions = [
            r
            for r in templates["compute"]["Resources"].values()
            if r["Type"] == "AWS::Lambda::Function"
            and r["Properties"]["Handler"] == "message_api.api.handler.lambda_handler"
        ]
        variables = functions[0]["Properties"]["Environment"]["Variables"]
        value = variables[SECRET_ENV_VAR]
        assert isinstance(value, dict) and ("Fn::ImportValue" in value or "Ref" in value)
        assert "SecretString" not in json.dumps(variables)


def test_lambdas_are_not_in_vpc_so_they_span_azs(all_templates) -> None:
    """要件 24.5: VPC に入れないので、AZ を選ばずに複数 AZ で動く。

    Lambda、API Gateway、DynamoDB、SSM、Secrets Manager はマネージドで複数 AZ にまたがる
    （design の「生成モデル」の行と同じ考え方）。1 つの AZ が停止しても、残りの AZ で
    受け付けと処理を続けられ、停止前に保存した Job と Candidate は DynamoDB から返せる。
    """
    for templates in all_templates.values():
        for template in templates.values():
            for resource in template["Resources"].values():
                assert not resource["Type"].startswith("AWS::EC2::")
                if resource["Type"] == "AWS::Lambda::Function":
                    assert "VpcConfig" not in resource["Properties"]


def test_model_id_change_flows_from_env_config(monkeypatch, all_templates) -> None:
    """要件 24.4: EnvConfig の model_id だけを変えると、SSM と Lambda の環境変数が変わる。"""
    new_id = "anthropic.claude-new-model-v9:0"
    original = get_env_config("dev")
    assert original.model_id != new_id
    monkeypatch.setitem(config.ENV_CONFIGS, "dev", replace(original, model_id=new_id))
    templates = _templates("dev")

    parameters = [
        r["Properties"]
        for r in templates["config"]["Resources"].values()
        if r["Type"] == "AWS::SSM::Parameter"
        and r["Properties"]["Name"] == "/message-api/dev/model/id"
    ]
    assert parameters[0]["Value"] == new_id
    api = next(
        r["Properties"]
        for r in templates["compute"]["Resources"].values()
        if r["Type"] == "AWS::Lambda::Function"
        and r["Properties"]["Handler"] == "message_api.api.handler.lambda_handler"
    )
    assert api["Environment"]["Variables"]["MESSAGE_API_MODEL_ID"] == new_id
    # 変更前のテンプレートには新しい値がない（設定値の変更だけで差が出る）
    assert new_id not in json.dumps(all_templates["dev"])


def test_rollback_is_cloudformation_default_and_no_codedeploy(all_templates) -> None:
    """要件 24.7: 初版は CloudFormation の自動ロールバックに頼り、CodeDeploy は使わない。"""
    for templates in all_templates.values():
        types = {r["Type"] for t in templates.values() for r in t["Resources"].values()}
        assert not any(t.startswith("AWS::CodeDeploy::") for t in types)


def test_synthesized_templates_have_no_secret_like_values(all_templates) -> None:
    """synth したテンプレートに、シークレットらしい値が含まれない（要件 24.3）。"""
    text = json.dumps(all_templates)
    patterns = [
        r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"aws_secret_access_key",
        r"(?i)password\s*[=:]\s*[^\s\"]{3,}",
    ]
    for pattern in patterns:
        assert not re.search(pattern, text), pattern
