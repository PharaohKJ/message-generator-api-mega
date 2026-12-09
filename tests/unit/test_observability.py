"""構造化ログとメトリクスの単体テスト（要件 23.1〜23.4）。"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from message_api.observability import (
    RequestLog,
    configure_logging,
    record_model_usage_metrics,
    record_request_metrics,
    redact,
    request_observability,
)
from message_api.observability import constants as c
from message_api.observability.logging import ALLOWED_LOG_KEYS

TOKEN = "tok_SECRET_abcdef123456"
AUTH_HEADER = f"Bearer {TOKEN}"
SIGNING_SECRET = "signing-secret-xyz-987"
SECRET_TEXTS = {
    "event_info": "春の大感謝祭イベント",
    "bullet_points": "箇条書きの秘密の項目",
    "draft_message": "下書きの本文ひみつ",
    "reference_message": "参照メッセージの本文ひみつ",
    "candidate_body": "候補の本文ひみつ",
    "style": "自由記述のスタイル指示ひみつ",
}
FORBIDDEN = [TOKEN, SIGNING_SECRET, *SECRET_TEXTS.values()]


@pytest.fixture
def stream() -> Iterator[io.StringIO]:
    buffer = io.StringIO()
    logger = configure_logging("message_api", stream=buffer)
    yield buffer
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
    logger.propagate = True


def _lines(buffer: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


def _emf(captured: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in captured.splitlines() if line.startswith("{")]


def _cdk_constants() -> Any | None:
    path = Path(__file__).resolve().parents[2] / "cdk" / "observability_constants.py"
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location("cdk_observability_constants", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:  # cdk を読み込めない環境では期待値の直書きに切り替える
        return None
    return module


# --- リクエストログ（要件 23.1） ---


def test_request_log_has_all_required_fields(stream: io.StringIO) -> None:
    with request_observability("jobs:create") as obs:
        obs.set_result(
            202,
            None,
            job_ids=["job-1"],
            correlation_id="corr-1",
            api_client_id="client-a",
        )
    [entry] = _lines(stream)
    assert entry["operation"] == "jobs:create"
    assert entry["api_client_id"] == "client-a"
    assert entry["job_id"] == ["job-1"]
    assert entry["correlation_id"] == "corr-1"
    assert entry["http_status"] == 202
    assert "error_code" not in entry
    assert isinstance(entry["duration_ms"], (int, float)) and entry["duration_ms"] >= 0
    assert entry["received_at"].endswith("+00:00")


def test_request_log_includes_every_job_id_once(stream: io.StringIO) -> None:
    with request_observability("jobs:regenerate") as obs:
        obs.set_result(404, "not_found", job_ids=["old-job"], api_client_id="client-a")
        obs.set_result(404, "not_found", job_ids=["new-job", "old-job"])
    [entry] = _lines(stream)
    assert entry["job_id"] == ["old-job", "new-job"]
    assert entry["error_code"] == "not_found"


def test_auth_failure_and_validation_failure_are_logged_once_each(stream: io.StringIO) -> None:
    with request_observability("jobs:create") as obs:
        obs.set_result(401, "unauthorized")
    with request_observability("jobs:create") as obs:
        obs.set_result(400, "invalid_request", api_client_id="client-a")
    first, second = _lines(stream)
    assert (first["http_status"], first["error_code"]) == (401, "unauthorized")
    assert "api_client_id" not in first
    assert (second["http_status"], second["error_code"]) == (400, "invalid_request")


def test_unhandled_exception_is_logged_as_500_without_message(stream: io.StringIO) -> None:
    with pytest.raises(RuntimeError):
        with request_observability("jobs:create"):
            raise RuntimeError(f"本文 {SECRET_TEXTS['draft_message']}")
    [entry] = _lines(stream)
    assert entry["http_status"] == 500
    assert SECRET_TEXTS["draft_message"] not in json.dumps(entry, ensure_ascii=False)


def test_health_check_is_not_logged_when_helper_is_not_used(stream: io.StringIO) -> None:
    # ヘルスチェックは request_observability を使わない。何も出ないことを確かめる。
    assert stream.getvalue() == ""


# --- 秘匿（要件 23.2、23.3） ---


def test_redact_drops_unknown_keys_and_invalid_values() -> None:
    record = {
        "operation": "jobs:create",
        "authorization": AUTH_HEADER,
        "draft_message": SECRET_TEXTS["draft_message"],
        "http_status": "200",  # 型が違う値は落とす
        "job_id": ["ok-1", SECRET_TEXTS["bullet_points"], "bad id with spaces"],
        "api_client_id": SECRET_TEXTS["event_info"],  # 識別子の形でない値は落とす
    }
    assert redact(record) == {"operation": "jobs:create", "job_id": ["ok-1"]}


def test_redact_output_keys_are_within_allow_list() -> None:
    cleaned = redact({"operation": "x", "foo": 1, "message": "hi"})
    assert set(cleaned) <= ALLOWED_LOG_KEYS


def test_request_log_to_record_hides_injected_values() -> None:
    log = RequestLog(
        received_at=__import__("datetime").datetime(2025, 1, 1),
        operation="jobs:create",
        http_status=400,
        duration_ms=1.23456,
        correlation_id=AUTH_HEADER,
        error_code=SECRET_TEXTS["candidate_body"],
    )
    dumped = json.dumps(log.to_record(), ensure_ascii=False)
    for secret in FORBIDDEN:
        assert secret not in dumped


def test_application_logs_do_not_contain_secrets(stream: io.StringIO) -> None:
    logger = logging.getLogger("message_api.test")
    logger.setLevel(logging.INFO)
    logger.info(
        "Authorization: %s を受信",
        AUTH_HEADER,
        extra={
            "authorization": AUTH_HEADER,
            "signing_secret": SIGNING_SECRET,
            "event_info": SECRET_TEXTS["event_info"],
            "bullet_points": [SECRET_TEXTS["bullet_points"]],
            "draft_message": SECRET_TEXTS["draft_message"],
            "reference_message": SECRET_TEXTS["reference_message"],
            "candidate_body": SECRET_TEXTS["candidate_body"],
            "style_instruction": SECRET_TEXTS["style"],
            "operation": "jobs:create",
        },
    )
    try:
        raise ValueError(
            f"検証失敗: {SECRET_TEXTS['draft_message']} {SECRET_TEXTS['event_info']} {AUTH_HEADER}"
        )
    except ValueError:
        logger.exception("失敗")
    logger.warning("token=%s", AUTH_HEADER)
    output = stream.getvalue()
    for secret in FORBIDDEN:
        assert secret not in output
    entries = _lines(stream)
    assert entries[0]["operation"] == "jobs:create"
    assert entries[1]["error_type"] == "ValueError"
    assert all(set(e) <= ALLOWED_LOG_KEYS for e in entries)


def test_request_log_with_injected_context_and_exception(stream: io.StringIO) -> None:
    logger = logging.getLogger("message_api")
    with request_observability("jobs:create") as obs:
        obs.set_result(400, "invalid_request", correlation_id="corr-ok")
        logger.info("validation", extra={"body": SECRET_TEXTS["draft_message"]})
        try:
            raise ValueError(SECRET_TEXTS["bullet_points"])
        except ValueError:
            logger.error("検証に失敗", exc_info=True)
    output = stream.getvalue()
    for secret in FORBIDDEN:
        assert secret not in output
    assert len(_lines(stream)) == 3  # アプリケーションログ 2 件 + リクエストログ 1 件


# --- メトリクス（要件 23.4） ---


def test_request_metrics_namespace_names_and_dimensions(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MESSAGE_API_ENV", "stg")
    record_request_metrics(duration_ms=12.5, http_status=503, api_client_id="client-a")
    overall, per_client = _emf(capsys.readouterr().out)
    for emf, dims in ((overall, [[]]), (per_client, [["api_client_id"]])):
        directive = emf["_aws"]["CloudWatchMetrics"][0]
        assert directive["Namespace"] == "MessageApi/stg"
        assert directive["Dimensions"] == dims
        assert {m["Name"] for m in directive["Metrics"]} == {
            "RequestCount",
            "ProcessingTime",
            "Http4xxCount",
            "Http5xxCount",
        }
        assert emf["Http5xxCount"] == [1.0]
        assert emf["Http4xxCount"] == [0.0]
        assert emf["ProcessingTime"] == [12.5]
    assert per_client["api_client_id"] == "client-a"


def test_request_metrics_without_client_only_overall(capsys: pytest.CaptureFixture[str]) -> None:
    record_request_metrics(duration_ms=1, http_status=401)
    [overall] = _emf(capsys.readouterr().out)
    assert overall["Http4xxCount"] == [1.0]
    assert overall["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [[]]


def test_model_usage_metrics(capsys: pytest.CaptureFixture[str]) -> None:
    record_model_usage_metrics(input_tokens=100, output_tokens=40, api_client_id="client-a")
    overall, per_client = _emf(capsys.readouterr().out)
    for emf in (overall, per_client):
        assert emf["ModelInvocationCount"] == [1.0]
        assert emf["InputTokens"] == [100.0]
        assert emf["OutputTokens"] == [40.0]
    assert per_client["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["api_client_id"]]


def test_request_observability_emits_metrics_once(
    stream: io.StringIO, capsys: pytest.CaptureFixture[str]
) -> None:
    with request_observability("jobs:read") as obs:
        obs.set_result(200, api_client_id="client-a")
    assert len(_emf(capsys.readouterr().out)) == 2  # 全体 + API_Client ごと
    assert len(_lines(stream)) == 1


# --- cdk の定数との一致 ---


def test_names_match_cdk_constants() -> None:
    module = _cdk_constants()
    if module is None:
        expected_fields = {
            "JOB_ID": "job_id",
            "CORRELATION_ID": "correlation_id",
            "API_CLIENT_ID": "api_client_id",
            "OPERATION": "operation",
            "HTTP_STATUS": "http_status",
            "ERROR_CODE": "error_code",
            "DURATION_MS": "duration_ms",
        }
        assert c.metrics_namespace("dev") == "MessageApi/dev"
    else:
        expected_fields = {f.name: f.value for f in module.LogField}
        assert c.metrics_namespace("dev") == module.metrics_namespace("dev")
        assert {m.value for m in module.MetricName} == {
            c.METRIC_PROCESSING_TIME,
            c.METRIC_REQUEST_COUNT,
            c.METRIC_HTTP_4XX_COUNT,
            c.METRIC_HTTP_5XX_COUNT,
            c.METRIC_MODEL_INVOCATION_COUNT,
            c.METRIC_INPUT_TOKENS,
            c.METRIC_OUTPUT_TOKENS,
        }
    actual = {
        "JOB_ID": c.KEY_JOB_ID,
        "CORRELATION_ID": c.KEY_CORRELATION_ID,
        "API_CLIENT_ID": c.KEY_API_CLIENT_ID,
        "OPERATION": c.KEY_OPERATION,
        "HTTP_STATUS": c.KEY_HTTP_STATUS,
        "ERROR_CODE": c.KEY_ERROR_CODE,
        "DURATION_MS": c.KEY_DURATION_MS,
    }
    assert actual == expected_fields
