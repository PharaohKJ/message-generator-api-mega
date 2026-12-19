"""Lambda 実行ロールの Bedrock 権限（最小権限）のアサーションテスト（要件 24.4）。

Converse API の呼び出しに必要な IAM アクションは bedrock:InvokeModel だけ
（ConverseStream は bedrock:InvokeModelWithResponseStream だが、ストリーミングは使わない）。
"""

import aws_cdk as cdk
from aws_cdk.assertions import Template

from config import get_env_config
from stacks.compute_stack import ComputeStack
from stacks.config_stack import ConfigStack
from stacks.data_stack import DataStack
from stacks.observability_stack import ObservabilityStack

TOKYO = cdk.Environment(account="123456789012", region="ap-northeast-1")
API_HANDLER = "message_api.api.handler.lambda_handler"
OTHER_HANDLERS = (
    "message_api.api.authorizer.lambda_handler",
    "message_api.workers.deletion_worker.lambda_handler",
    "message_api.workers.stale_job_reaper.lambda_handler",
)


def _template(env_name: str = "dev") -> tuple[Template, str]:
    env_config = get_env_config(env_name)
    app = cdk.App()
    data = DataStack(app, "data", env_config=env_config, env=TOKYO)
    config = ConfigStack(app, "config", env_config=env_config, env=TOKYO)
    obs = ObservabilityStack(app, "obs", env_config=env_config, env=TOKYO)
    stack = ComputeStack(
        app,
        "compute",
        env_config=env_config,
        data_stack=data,
        config_stack=config,
        observability_stack=obs,
        env=TOKYO,
    )
    return Template.from_stack(stack), env_config.model_id


def _role_logical_id(template: Template, handler: str) -> str:
    functions = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": handler}}
    )
    assert len(functions) == 1
    return next(iter(functions.values()))["Properties"]["Role"]["Fn::GetAtt"][0]


def _statements_for_role(template: Template, role_id: str) -> list[dict]:
    result: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        props = policy["Properties"]
        if {"Ref": role_id} not in props["Roles"]:
            continue
        statement = props["PolicyDocument"]["Statement"]
        result.extend(statement if isinstance(statement, list) else [statement])
    return result


def _resolve(resource) -> str:
    """Fn::Join で組み立てた ARN を文字列にする（AWS::Partition は aws とみなす）。"""
    if isinstance(resource, str):
        return resource
    parts = resource["Fn::Join"][1]
    return "".join("aws" if p == {"Ref": "AWS::Partition"} else p for p in parts)


def _resolve_all(resource) -> str:
    return "".join(_resolve(r) for r in _as_list(resource))


def _as_list(value) -> list:
    return value if isinstance(value, list) else [value]


def _bedrock_statements(statements: list[dict]) -> list[dict]:
    return [s for s in statements if any(a.startswith("bedrock:") for a in _as_list(s["Action"]))]


def test_api_handler_may_only_invoke_the_configured_foundation_model_in_tokyo() -> None:
    template, model_id = _template()
    statements = _statements_for_role(template, _role_logical_id(template, API_HANDLER))
    bedrock = _bedrock_statements(statements)
    assert len(bedrock) == 1
    assert bedrock[0]["Effect"] == "Allow"
    # Converse に必要なのは InvokeModel だけ。ストリーミングの権限は付けない。
    assert _as_list(bedrock[0]["Action"]) == ["bedrock:InvokeModel"]
    assert [_resolve(r) for r in _as_list(bedrock[0]["Resource"])] == [
        f"arn:aws:bedrock:ap-northeast-1::foundation-model/{model_id}"
    ]


def test_lambdas_that_do_not_call_bedrock_have_no_bedrock_permission() -> None:
    template, _ = _template()
    for handler in OTHER_HANDLERS:
        statements = _statements_for_role(template, _role_logical_id(template, handler))
        assert statements  # ロールにポリシーは付いている（取りこぼしの検知）
        assert _bedrock_statements(statements) == []


def test_bedrock_permission_is_only_in_the_api_handler_role() -> None:
    template, _ = _template()
    api_role = _role_logical_id(template, API_HANDLER)
    for policy in template.find_resources("AWS::IAM::Policy").values():
        props = policy["Properties"]
        statements = _as_list(props["PolicyDocument"]["Statement"])
        if _bedrock_statements(statements):
            assert props["Roles"] == [{"Ref": api_role}]


def test_no_bedrock_wildcards_in_any_policy() -> None:
    template, _ = _template()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in _as_list(policy["Properties"]["PolicyDocument"]["Statement"]):
            actions = _as_list(statement["Action"])
            assert not any(a == "*" or a.startswith("bedrock:*") for a in actions)
            if _bedrock_statements([statement]):
                assert "*" not in _resolve_all(statement["Resource"])
                assert "Condition" not in statement


def test_only_metric_publishing_uses_a_wildcard_resource() -> None:
    """* のリソースは cloudwatch:PutMetricData（名前空間の条件つき）だけ。"""
    template, _ = _template()
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in _as_list(policy["Properties"]["PolicyDocument"]["Statement"]):
            if "*" in _as_list(statement["Resource"]):
                assert _as_list(statement["Action"]) == ["cloudwatch:PutMetricData"]
                assert "cloudwatch:namespace" in statement["Condition"]["StringEquals"]


def test_model_arn_follows_each_environment_model_id() -> None:
    for env_name in ("dev", "stg", "prod"):
        template, model_id = _template(env_name)
        statements = _statements_for_role(template, _role_logical_id(template, API_HANDLER))
        resources = [_resolve(r) for r in _as_list(_bedrock_statements(statements)[0]["Resource"])]
        assert resources == [f"arn:aws:bedrock:ap-northeast-1::foundation-model/{model_id}"]
