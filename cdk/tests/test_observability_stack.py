"""ObservabilityStack のアサーションテスト。"""

import aws_cdk as cdk
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Match, Template

from config import get_env_config
from stacks.observability_stack import ObservabilityStack


def _template(env_name: str, with_function: bool = False) -> Template:
    app = cdk.App()
    function = None
    if with_function:
        # スケジュールのターゲットに使うダミーの Lambda 関数（別スタック）
        dummy_stack = cdk.Stack(app, "dummy")
        function = lambda_.Function(
            dummy_stack,
            "Fn",
            runtime=lambda_.Runtime.PYTHON_3_12,
            handler="index.handler",
            code=lambda_.Code.from_inline("def handler(e, c): pass"),
        )
    stack = ObservabilityStack(
        app, "obs", env_config=get_env_config(env_name), deletion_worker_function=function
    )
    return Template.from_stack(stack)


def test_four_log_groups_with_90_days_retention() -> None:
    template = _template("dev")
    template.resource_count_is("AWS::Logs::LogGroup", 4)
    for component in ("api", "authorizer", "deletion-worker", "stale-job-reaper"):
        template.has_resource_properties(
            "AWS::Logs::LogGroup",
            {"LogGroupName": f"/message-api/dev/{component}", "RetentionInDays": 90},
        )


def test_log_group_removal_policy_follows_env() -> None:
    _template("dev").has_resource("AWS::Logs::LogGroup", {"DeletionPolicy": "Delete"})
    _template("prod").has_resource("AWS::Logs::LogGroup", {"DeletionPolicy": "Retain"})


def test_saved_queries_for_job_id_correlation_id_and_5xx() -> None:
    template = _template("dev")
    template.resource_count_is("AWS::Logs::QueryDefinition", 3)
    queries = template.find_resources("AWS::Logs::QueryDefinition")
    strings = {q["Properties"]["Name"]: q["Properties"]["QueryString"] for q in queries.values()}
    assert "job_id = " in strings["message-api-dev/search-by-job-id"]
    assert "correlation_id = " in strings["message-api-dev/search-by-correlation-id"]
    assert "http_status >= 500" in strings["message-api-dev/errors-5xx"]


def test_metric_filter_counts_5xx_in_namespace() -> None:
    _template("dev").has_resource_properties(
        "AWS::Logs::MetricFilter",
        {
            "MetricTransformations": [
                Match.object_like(
                    {"MetricNamespace": "MessageApi/dev", "MetricName": "Http5xxCount"}
                )
            ]
        },
    )


def test_no_schedule_without_function() -> None:
    _template("dev").resource_count_is("AWS::Scheduler::Schedule", 0)


def test_schedule_runs_hourly_and_targets_function() -> None:
    template = _template("dev", with_function=True)
    template.has_resource_properties(
        "AWS::Scheduler::Schedule",
        {
            "ScheduleExpression": "rate(1 hour)",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": Match.object_like({"Arn": Match.any_value(), "RoleArn": Match.any_value()}),
        },
    )
    template.has_resource_properties(
        "AWS::IAM::Policy",
        {
            "PolicyDocument": {
                "Statement": Match.array_with(
                    [Match.object_like({"Action": "lambda:InvokeFunction"})]
                )
            }
        },
    )


def test_no_alarms_or_sns() -> None:
    template = _template("prod", with_function=True)
    template.resource_count_is("AWS::CloudWatch::Alarm", 0)
    template.resource_count_is("AWS::SNS::Topic", 0)
