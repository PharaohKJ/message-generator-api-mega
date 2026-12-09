"""ゲートウェイレスポンスのアサーションテスト（要件 14.1、22.3）。"""

import json
from dataclasses import replace

import aws_cdk as cdk
from aws_cdk.assertions import Template

from config import get_env_config
from message_api.domain.enums import ErrorCode
from message_api.domain.errors import http_status_for, is_retryable
from stacks.compute_stack import ComputeStack
from stacks.config_stack import ConfigStack
from stacks.data_stack import DataStack
from stacks.gateway_responses import GATEWAY_ERRORS, RETRY_AFTER_SECONDS
from stacks.observability_stack import ObservabilityStack


def _template() -> Template:
    env_config = replace(get_env_config("dev"))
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


def _gateway_responses() -> dict[str, dict]:
    """レスポンスの種類をキーにした、ゲートウェイレスポンスの Properties。"""
    resources = _template().find_resources("AWS::ApiGateway::GatewayResponse")
    return {r["Properties"]["ResponseType"]: r["Properties"] for r in resources.values()}


def test_必要な種類のゲートウェイレスポンスが存在する() -> None:
    required = {
        "UNAUTHORIZED",
        "ACCESS_DENIED",
        "THROTTLED",
        "QUOTA_EXCEEDED",
        "BAD_REQUEST_BODY",
        "BAD_REQUEST_PARAMETERS",
        "REQUEST_TOO_LARGE",
        "INTEGRATION_TIMEOUT",
        "INTEGRATION_FAILURE",
        "DEFAULT_5XX",
        "MISSING_AUTHENTICATION_TOKEN",
    }
    assert required <= set(_gateway_responses())


def test_本文は_errorresponse_の_json_でコードは対応表どおり() -> None:
    responses = _gateway_responses()
    for spec in GATEWAY_ERRORS:
        props = responses[spec.response_type.response_type]
        body = json.loads(props["ResponseTemplates"]["application/json"])
        code = ErrorCode(body["error_code"])
        assert set(body) == {"error_code", "message", "retryable", "job_id", "errors"}
        assert body["retryable"] is is_retryable(code), spec.response_type
        assert body["job_id"] is None and body["errors"] == []
        assert "$" not in body["message"] and "#" not in body["message"]
        assert props["ResponseParameters"]["gatewayresponse.header.Content-Type"] == (
            "'application/json'"
        )
        if spec.status_code is not None:
            assert props["StatusCode"] == spec.status_code
            assert int(spec.status_code) == http_status_for(code), spec.response_type


def test_主要なエラーのコードとステータス() -> None:
    expected = {
        "UNAUTHORIZED": ("401", "unauthorized"),
        "ACCESS_DENIED": ("403", "forbidden"),
        "THROTTLED": ("429", "rate_limit_exceeded"),
        "QUOTA_EXCEEDED": ("429", "rate_limit_exceeded"),
        "BAD_REQUEST_BODY": ("400", "invalid_request"),
        "BAD_REQUEST_PARAMETERS": ("400", "invalid_request"),
        "REQUEST_TOO_LARGE": ("413", "request_too_large"),
        "INTEGRATION_TIMEOUT": ("504", "timeout"),
        "INTEGRATION_FAILURE": ("500", "internal_error"),
        "MISSING_AUTHENTICATION_TOKEN": ("404", "not_found"),
    }
    responses = _gateway_responses()
    for response_type, (status, code) in expected.items():
        props = responses[response_type]
        body = json.loads(props["ResponseTemplates"]["application/json"])
        assert (props["StatusCode"], body["error_code"]) == (status, code), response_type


def test_429_は_retry_after_を_1_以上の整数で持つ() -> None:
    assert RETRY_AFTER_SECONDS >= 1
    responses = _gateway_responses()
    for response_type in ("THROTTLED", "QUOTA_EXCEEDED"):
        header = responses[response_type]["ResponseParameters"][
            "gatewayresponse.header.Retry-After"
        ]
        assert header == f"'{RETRY_AFTER_SECONDS}'"
    # 429 以外には付けない
    assert (
        "gatewayresponse.header.Retry-After" not in responses["UNAUTHORIZED"]["ResponseParameters"]
    )
