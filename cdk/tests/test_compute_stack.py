"""ComputeStack のアサーションテスト。"""

import json
from dataclasses import replace
from pathlib import Path

import aws_cdk as cdk
import yaml
from aws_cdk.assertions import Match, Template

from config import get_env_config
from stacks.compute_stack import OPERATIONS, ComputeStack
from stacks.config_stack import ConfigStack
from stacks.data_stack import DataStack
from stacks.observability_stack import ObservabilityStack


def _template(env_name: str = "dev", **overrides) -> Template:
    env_config = replace(get_env_config(env_name), **overrides)
    app = cdk.App()
    data = DataStack(app, "data", env_config=env_config)
    config = ConfigStack(app, "config", env_config=env_config)
    obs = ObservabilityStack(app, "obs", env_config=env_config)
    stack = ComputeStack(
        app,
        "compute",
        env_config=env_config,
        data_stack=data,
        config_stack=config,
        observability_stack=obs,
    )
    return Template.from_stack(stack)


def _function_props(template: Template, handler: str) -> dict:
    functions = template.find_resources(
        "AWS::Lambda::Function", {"Properties": {"Handler": handler}}
    )
    assert len(functions) == 1
    return next(iter(functions.values()))["Properties"]


def test_four_lambda_functions_with_entry_points() -> None:
    template = _template()
    template.resource_count_is("AWS::Lambda::Function", 4)
    for handler in (
        "message_api.api.handler.lambda_handler",
        "message_api.api.authorizer.lambda_handler",
        "message_api.workers.deletion_worker.lambda_handler",
        "message_api.workers.stale_job_reaper.lambda_handler",
    ):
        props = _function_props(template, handler)
        assert props["Runtime"] == "python3.12"


def test_api_handler_timeout_is_longer_than_sync_timeout() -> None:
    template = _template()
    props = _function_props(template, "message_api.api.handler.lambda_handler")
    sync_timeout = int(props["Environment"]["Variables"]["SYNC_TIMEOUT_SECONDS"])
    assert sync_timeout == 25
    assert props["Timeout"] > sync_timeout
    authorizer = _function_props(template, "message_api.api.authorizer.lambda_handler")
    assert authorizer["Timeout"] == 5


def test_environment_variables() -> None:
    template = _template()
    api = _function_props(template, "message_api.api.handler.lambda_handler")
    variables = api["Environment"]["Variables"]
    assert variables["MESSAGE_API_ENV"] == "dev"
    assert "TABLE_NAME" in variables
    assert variables["MODEL_ID_PARAMETER_NAME"]
    assert variables["POWERTOOLS_METRICS_NAMESPACE"] == "MessageApi/dev"
    # 既定は本物の Bedrock（MESSAGE_API_MODEL を設定しない）
    assert "MESSAGE_API_MODEL" not in variables
    authorizer = _function_props(template, "message_api.api.authorizer.lambda_handler")
    assert "TABLE_NAME" in authorizer["Environment"]["Variables"]


def test_mock_model_can_be_selected_by_env_config() -> None:
    template = _template(model_mode="mock")
    api = _function_props(template, "message_api.api.handler.lambda_handler")
    assert api["Environment"]["Variables"]["MESSAGE_API_MODEL"] == "mock"


def _statements(template: Template) -> list[dict]:
    result: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        statement = policy["Properties"]["PolicyDocument"]["Statement"]
        result.extend(statement if isinstance(statement, list) else [statement])
    return result


def _actions(statement: dict) -> list[str]:
    actions = statement["Action"]
    return actions if isinstance(actions, list) else [actions]


def test_iam_permissions() -> None:
    template = _template()
    statements = _statements(template)
    all_actions = {a for s in statements for a in _actions(s)}
    assert {"bedrock:InvokeModel", "ssm:GetParameter", "dynamodb:PutItem", "kms:Decrypt"} <= (
        all_actions
    )
    # PutMetricData は名前空間に限定する
    metric = [s for s in statements if "cloudwatch:PutMetricData" in _actions(s)]
    assert len(metric) == 1
    assert metric[0]["Condition"] == {"StringEquals": {"cloudwatch:namespace": "MessageApi/dev"}}
    # Bedrock は基盤モデルの ARN だけ
    bedrock = [s for s in statements if "bedrock:InvokeModel" in _actions(s)]
    assert len(bedrock) == 1
    assert "foundation-model/" in str(bedrock[0]["Resource"])
    # オーソライザーは読み取りだけ。書き込みを許可する文は 1 つのポリシーにしか現れない。
    writers = [s for s in statements if "dynamodb:DeleteItem" in _actions(s)]
    assert len(writers) == 2  # API ハンドラと削除ワーカー
    authorizer_only = [
        s for s in statements if _actions(s) == ["dynamodb:GetItem", "dynamodb:Query"]
    ]
    assert len(authorizer_only) == 1


def test_rest_api_is_regional_with_long_integration_timeout() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::ApiGateway::RestApi",
        {
            "EndpointConfiguration": {"Types": ["REGIONAL"]},
            "ApiKeySourceType": "AUTHORIZER",
        },
    )
    methods = template.find_resources("AWS::ApiGateway::Method")
    assert len(methods) == len(OPERATIONS) == 38
    for method in methods.values():
        assert method["Properties"]["Integration"]["TimeoutInMillis"] > 29000


def test_api_handler_has_one_permission_scoped_to_the_rest_api() -> None:
    # メソッドごとの許可（既定）に戻すと、Lambda のリソースポリシーが上限の 20 KB を超えて
    # デプロイが失敗する（38 経路 × 2 文）。API ハンドラへの許可が 1 つで、
    # この REST API の全ステージ・全メソッド・全経路（/*/*/*）に限られることを確かめる。
    template = _template()
    permissions = template.find_resources("AWS::Lambda::Permission")
    api_function_ids = [
        logical_id
        for logical_id, resource in template.find_resources("AWS::Lambda::Function").items()
        if resource["Properties"]["Handler"] == "message_api.api.handler.lambda_handler"
    ]
    assert len(api_function_ids) == 1
    to_api = [
        p["Properties"]
        for p in permissions.values()
        if p["Properties"]["FunctionName"] == {"Fn::GetAtt": [api_function_ids[0], "Arn"]}
    ]
    assert len(to_api) == 1
    assert to_api[0]["Principal"] == "apigateway.amazonaws.com"
    source = json.dumps(to_api[0]["SourceArn"])
    rest_api_ids = list(template.find_resources("AWS::ApiGateway::RestApi"))
    assert len(rest_api_ids) == 1
    assert rest_api_ids[0] in source
    assert source.endswith('"/*/*/*"]]}')
    # オーソライザーの分を合わせても、許可は 2 つだけ
    assert len(permissions) == 2


def test_authorizer_is_attached_except_health() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::ApiGateway::Authorizer",
        {
            "Type": "REQUEST",
            # キャッシュはトークンごと（ポリシーはステージのすべての経路を許可する）
            "IdentitySource": "method.request.header.Authorization",
            "AuthorizerResultTtlInSeconds": 60,
        },
    )
    methods = template.find_resources("AWS::ApiGateway::Method")
    none_auth = [m for m in methods.values() if m["Properties"]["AuthorizationType"] == "NONE"]
    custom = [m for m in methods.values() if m["Properties"]["AuthorizationType"] == "CUSTOM"]
    assert len(none_auth) == 1
    assert len(custom) == 37
    assert all(m["Properties"]["ApiKeyRequired"] for m in custom)


def test_usage_plan_exists() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::ApiGateway::UsagePlan",
        {"Throttle": {"RateLimit": 10, "BurstLimit": 20}},
    )
    template.resource_count_is("AWS::ApiGateway::ApiKey", 1)


def test_custom_domain_uses_tls_1_2_only_when_configured() -> None:
    template = _template()
    template.resource_count_is("AWS::ApiGateway::DomainName", 0)
    arn = "arn:aws:acm:ap-northeast-1:123456789012:certificate/abc"
    template = _template(api_domain_name="api.example.com", api_certificate_arn=arn)
    template.has_resource_properties(
        "AWS::ApiGateway::DomainName",
        {"SecurityPolicy": "TLS_1_2", "DomainName": "api.example.com"},
    )


def test_deletion_schedule_is_in_compute_stack() -> None:
    template = _template()
    # 削除ワーカーと、停滞 Job の回収ワーカー（5 分ごと）の 2 つ
    template.resource_count_is("AWS::Scheduler::Schedule", 2)
    template.has_resource_properties(
        "AWS::Scheduler::Schedule", {"ScheduleExpression": Match.string_like_regexp("rate")}
    )


# ---- タスク 8.3: Usage Plan（要件 22.1、22.3、22.7） ----

_CLIENT_KEY = "k" * 32


def _client(rate: int, client_id: str = "client-a", key: str = _CLIENT_KEY):
    from config import ApiClientRateLimit

    return ApiClientRateLimit(client_id, key, rate)


def test_default_usage_plan_is_attached_to_stage_with_api_key() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::ApiGateway::UsagePlan",
        {
            "Throttle": {"RateLimit": 10, "BurstLimit": 20},
            "ApiStages": Match.array_with([Match.object_like({"Stage": Match.any_value()})]),
        },
    )
    template.resource_count_is("AWS::ApiGateway::UsagePlanKey", 1)


def test_usage_plan_per_api_client_from_env_config() -> None:
    template = _template(api_clients=(_client(50),))
    template.resource_count_is("AWS::ApiGateway::UsagePlan", 2)
    template.has_resource_properties(
        "AWS::ApiGateway::UsagePlan",
        {"Throttle": {"RateLimit": 50, "BurstLimit": 100}},
    )
    # 流量キーと同じ値の API キー（バケットは API キーごとに独立。要件 22.7）
    template.has_resource_properties(
        "AWS::ApiGateway::ApiKey", {"Value": _CLIENT_KEY, "Enabled": True}
    )
    template.resource_count_is("AWS::ApiGateway::ApiKey", 2)
    template.resource_count_is("AWS::ApiGateway::UsagePlanKey", 2)


def test_out_of_range_rate_limit_fails_synth() -> None:
    import pytest

    for bad in (0, 1001):
        with pytest.raises(ValueError):
            _template(api_clients=(_client(bad),))


def test_health_does_not_require_api_key() -> None:
    template = _template()
    methods = template.find_resources("AWS::ApiGateway::Method")
    health = [
        m
        for m in methods.values()
        if m["Properties"]["HttpMethod"] == "GET" and m["Properties"]["AuthorizationType"] == "NONE"
    ]
    assert len(health) == 1
    assert not health[0]["Properties"].get("ApiKeyRequired")


def test_throttled_gateway_response_is_429_with_retry_after() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::ApiGateway::GatewayResponse",
        {
            "ResponseType": "THROTTLED",
            "StatusCode": "429",
            "ResponseParameters": Match.object_like({"gatewayresponse.header.Retry-After": "'1'"}),
        },
    )


# ---- タスク 11.5: 停滞 Job の回収ワーカー（要件 24.8）と秘密情報（要件 24.3） ----
def test_stale_job_reaper_schedule_is_every_five_minutes() -> None:
    template = _template()
    template.has_resource_properties(
        "AWS::Scheduler::Schedule",
        {
            "Name": "message-api-dev-stale-job-reaper",
            "ScheduleExpression": "rate(5 minutes)",
        },
    )


def test_stale_job_reaper_has_only_dynamodb_and_key_permissions() -> None:
    template = _template()
    reaper = _function_props(template, "message_api.workers.stale_job_reaper.lambda_handler")
    assert reaper["Environment"]["Variables"]["SYNC_TIMEOUT_SECONDS"] == "25"
    policies = template.find_resources("AWS::IAM::Policy")
    actions: set[str] = set()
    for policy in policies.values():
        roles = policy["Properties"]["Roles"]
        if not any("StaleJobReaperFunction" in str(role) for role in roles):
            continue
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            stmt_actions = statement["Action"]
            actions.update([stmt_actions] if isinstance(stmt_actions, str) else stmt_actions)
    assert actions
    assert all(a.startswith(("dynamodb:", "kms:")) for a in actions)


def test_api_function_receives_secret_arn_and_can_read_it() -> None:
    template = _template()
    api = _function_props(template, "message_api.api.handler.lambda_handler")
    assert "CLIENT_CREDENTIALS_SECRET_ARN" in api["Environment"]["Variables"]
    policies = json.dumps(template.find_resources("AWS::IAM::Policy"))
    assert "secretsmanager:GetSecretValue" in policies


def test_operations_match_openapi_paths() -> None:
    """OPERATIONS が、OpenAPI の paths（パスと HTTP メソッド）と過不足なく一致する。"""
    spec_path = Path(__file__).resolve().parents[2] / "openapi" / "message-api-v1.yaml"
    spec = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
    from_spec = {
        (path.strip("/"), method.upper()) for path, item in spec["paths"].items() for method in item
    }
    assert from_spec == set(OPERATIONS)
    assert len(OPERATIONS) == len(set(OPERATIONS)) == 38


def test_operations_match_routes() -> None:
    """OPERATIONS の /health 以外が、ROUTES（経路と操作名の表）と一致する。"""
    from message_api.domain.api_client import ROUTES

    routes = {(path.strip("/"), method) for method, path, _ in ROUTES}
    assert {op for op in OPERATIONS if op[0] != "health"} == routes


def test_every_route_has_a_resource_tree_node() -> None:
    """リソースの木に、OPERATIONS のすべてのパスの葉が作られる。"""
    template = _template()
    paths = {
        r["Properties"]["PathPart"]
        for r in template.find_resources("AWS::ApiGateway::Resource").values()
    }
    for path, _ in OPERATIONS:
        assert path.split("/")[-1] in paths
