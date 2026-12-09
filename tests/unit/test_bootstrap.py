"""起動処理 bootstrap と guard_request のテスト（要件 24.6）。moto を使う。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import boto3
import pytest
from moto import mock_aws

from message_api.api.bootstrap import (
    ENV_CLIENT_CREDENTIALS_SECRET,
    ENV_MODEL_ID_PARAMETER,
    ENV_PLATFORMS_PARAMETER,
    ENV_STYLE_PRESETS_PARAMETER,
    ITEM_CLIENT_CREDENTIALS,
    ITEM_MODEL_ID,
    bootstrap,
    guard_request,
)
from message_api.app.health import check_health

SECRET_VALUE = "super-secret-value-should-never-appear"
REGION = "ap-northeast-1"


class _OkProbe:
    def check(self) -> bool:
        return True


@pytest.fixture
def aws() -> Iterator[tuple[Any, Any, dict[str, str]]]:
    with mock_aws():
        ssm = boto3.client("ssm", region_name=REGION)
        secrets = boto3.client("secretsmanager", region_name=REGION)
        for name in ("model", "platforms", "presets"):
            ssm.put_parameter(Name=f"/message-api/test/{name}", Value="v", Type="String")
        arn = secrets.create_secret(Name="message-api/test/cred", SecretString=SECRET_VALUE)["ARN"]
        environ = {
            ENV_MODEL_ID_PARAMETER: "/message-api/test/model",
            ENV_PLATFORMS_PARAMETER: "/message-api/test/platforms",
            ENV_STYLE_PRESETS_PARAMETER: "/message-api/test/presets",
            ENV_CLIENT_CREDENTIALS_SECRET: arn,
        }
        yield ssm, secrets, environ


def test_all_loaded(aws) -> None:
    ssm, secrets, environ = aws
    boot = bootstrap(environ, ssm, secrets)
    assert boot.ok and boot.startup_errors == ()
    assert guard_request(boot, "create_generation_job") is None
    assert check_health(_OkProbe(), startup_errors=boot.startup_errors).status == 200


def test_failure_records_only_names(aws, caplog) -> None:
    ssm, secrets, environ = aws
    environ = {**environ, ENV_CLIENT_CREDENTIALS_SECRET: "missing-secret"}
    ssm.delete_parameter(Name="/message-api/test/model")
    with caplog.at_level(logging.INFO):
        boot = bootstrap(environ, ssm, secrets)
    assert set(boot.startup_errors) == {ITEM_MODEL_ID, ITEM_CLIENT_CREDENTIALS}
    assert SECRET_VALUE not in caplog.text
    assert ITEM_CLIENT_CREDENTIALS in caplog.text


def test_failed_startup_blocks_requests_except_health(aws, caplog) -> None:
    ssm, secrets, environ = aws
    boot = bootstrap({**environ, ENV_CLIENT_CREDENTIALS_SECRET: "missing"}, ssm, secrets)
    error = guard_request(boot, "get_candidate")
    assert error is not None
    assert error.http_status == 503
    assert error.error.retryable is True
    assert ITEM_CLIENT_CREDENTIALS not in error.error.message
    assert guard_request(boot, "health") is None
    with caplog.at_level(logging.ERROR):
        response = check_health(_OkProbe(), startup_errors=boot.startup_errors)
    assert response.status == 503
    assert ITEM_CLIENT_CREDENTIALS in caplog.text


def test_missing_environment_variable_is_failure(aws) -> None:
    ssm, secrets, environ = aws
    environ.pop(ENV_PLATFORMS_PARAMETER)
    boot = bootstrap(environ, ssm, secrets)
    assert boot.startup_errors == ("platforms",)
