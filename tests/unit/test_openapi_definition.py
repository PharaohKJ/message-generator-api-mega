"""OpenAPI 3 定義のスケルトンの検証（要件 17.1, 17.3, 17.5, 17.7）。"""

from pathlib import Path

import pytest
import yaml
from openapi_spec_validator import validate

SPEC_PATH = Path(__file__).resolve().parents[2] / "openapi" / "message-api-v1.yaml"

EXPECTED_OPERATIONS = {
    ("/health", "get"),
    ("/v1/platforms", "get"),
    ("/v1/style-presets", "get"),
    ("/v1/generation-jobs", "post"),
    ("/v1/generation-jobs/{job_id}", "get"),
    ("/v1/generation-jobs/{job_id}/regenerations", "post"),
    ("/v1/candidates", "get"),
    ("/v1/candidates/{candidate_id}", "get"),
    ("/v1/owners/{owner_id}", "delete"),
}

EXPECTED_ERROR_CODES = {
    "unauthorized",
    "forbidden",
    "invalid_request",
    "unsupported_value",
    "unsupported_delivery_mode",
    "unknown_style_preset",
    "reference_not_found",
    "candidate_not_in_parent_job",
    "request_too_large",
    "not_found",
    "parent_job_not_succeeded",
    "idempotency_key_conflict",
    "length_limit_unmet",
    "no_new_candidate",
    "content_policy_violation",
    "content_check_unavailable",
    "model_unavailable",
    "rate_limit_exceeded",
    "daily_quota_exceeded",
    "timeout",
    "invalid_callback_url",
    "internal_error",
    "service_unavailable",
}


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))


def test_仕様はOpenAPIとして妥当(spec: dict) -> None:
    validate(spec)


def test_全パスと操作が含まれる(spec: dict) -> None:
    actual = {
        (path, method)
        for path, item in spec["paths"].items()
        for method in item
        if method in {"get", "post", "put", "delete", "patch"}
    }
    assert actual == EXPECTED_OPERATIONS


def test_health以外のパスはv1で始まる(spec: dict) -> None:
    for path in spec["paths"]:
        assert path == "/health" or path.startswith("/v1/")


def test_校正の変更の種別は実装の列挙と同じ値になる(spec: dict) -> None:
    from message_api.domain.enums import ChangeKind

    enum = spec["components"]["schemas"]["ChangeKind"]["enum"]
    assert set(enum) == {kind.value for kind in ChangeKind}
    assert len(enum) == len(set(enum))


def test_検索結果の項目は要件_8_7_の項目だけを持ち_実装の応答と同じ形になる(spec: dict) -> None:
    from datetime import UTC, datetime

    from message_api.app.candidate_query import _record_to_dict
    from message_api.app.ports import CandidateRecord
    from message_api.domain.enums import GenerationMode

    schemas = spec["components"]["schemas"]
    assert schemas["CandidatePage"]["properties"]["items"]["items"] == {
        "$ref": "#/components/schemas/CandidateSummary"
    }
    summary = schemas["CandidateSummary"]
    fields = {
        "candidate_id",
        "job_id",
        "body",
        "generation_mode",
        "platform",
        "event_name",
        "event_ref",
        "created_at",
    }
    assert set(summary["properties"]) == fields
    assert set(summary["required"]) == fields
    record = CandidateRecord(
        "c1", "j1", "本文", GenerationMode.GENERATE, "x", None, None, datetime.now(UTC)
    )
    assert set(_record_to_dict(record)) == fields


def test_エラーコードの列挙が過不足なく含まれる(spec: dict) -> None:
    enum = spec["components"]["schemas"]["ErrorCode"]["enum"]
    assert set(enum) == EXPECTED_ERROR_CODES
    assert len(enum) == len(set(enum))


def test_予約したエラーコードの説明に初版で発生しない旨がある(spec: dict) -> None:
    description = spec["components"]["schemas"]["ErrorCode"]["description"]
    assert "初版では発生しない（予約）" in description


def test_delivery_modeは3値で省略時syncと初版の扱いを説明する(spec: dict) -> None:
    schema = spec["components"]["schemas"]["DeliveryMode"]
    assert schema["enum"] == ["sync", "callback", "pubsub"]
    assert schema["default"] == "sync"
    assert "unsupported_delivery_mode" in schema["description"]
    required = spec["components"]["schemas"]["GenerationRequest"]["required"]
    assert "delivery_mode" not in required


def test_認証はhealth以外で必須でhealthは空(spec: dict) -> None:
    assert spec["security"] == [{"bearerAuth": []}]
    scheme = spec["components"]["securitySchemes"]["bearerAuth"]
    assert (scheme["type"], scheme["scheme"]) == ("http", "bearer")
    assert spec["paths"]["/health"]["get"]["security"] == []
    for path, item in spec["paths"].items():
        if path == "/health":
            continue
        for operation in item.values():
            assert "security" not in operation


def test_result_envelopeが要件の項目を持つ(spec: dict) -> None:
    props = spec["components"]["schemas"]["ResultEnvelope"]["properties"]
    expected = {
        "job_id",
        "parent_job_id",
        "status",
        "message_type",
        "generation_mode",
        "platform",
        "style_parameters",
        "proofread_level",
        "reference_messages",
        "candidates",
        "warnings",
        "error",
        "correlation_id",
        "created_at",
        "updated_at",
    }
    assert expected <= set(props)
    assert props["created_at"]["format"] == "date-time"


def test_生成操作が要件のステータスを返し429はretry_afterを持つ(spec: dict) -> None:
    for path in ("/v1/generation-jobs", "/v1/generation-jobs/{job_id}/regenerations"):
        codes = set(spec["paths"][path]["post"]["responses"])
        assert {"200", "202", "400", "401", "403", "404", "409", "413", "422"} <= codes
        assert {"429", "503", "504"} <= codes
    too_many = spec["components"]["responses"]["TooManyRequests"]
    assert "Retry-After" in too_many["headers"]


def test_入力の上限と下限が要件の値になっている(spec: dict) -> None:
    schemas = spec["components"]["schemas"]
    request = schemas["GenerationRequest"]["properties"]
    assert request["owner_id"]["maxLength"] == 128
    assert request["idempotency_key"]["maxLength"] == 255
    assert request["draft_message"]["maxLength"] == 5000
    assert request["style_instruction"]["maxLength"] == 500
    assert (request["candidate_count"]["minimum"], request["candidate_count"]["maximum"]) == (1, 5)
    assert (request["bullet_points"]["minItems"], request["bullet_points"]["maxItems"]) == (1, 20)
    assert request["bullet_points"]["items"]["maxLength"] == 200
    assert request["reference_messages"]["maxItems"] == 5
    assert schemas["ReferenceMessageInput"]["properties"]["body"]["maxLength"] == 5000
    assert (
        schemas["RegenerationRequest"]["properties"]["additional_instruction"]["maxLength"] == 500
    )
    event = schemas["EventInfo"]["properties"]
    assert event["event_name"]["maxLength"] == 200
    assert event["url"]["maxLength"] == 2048
    assert event["extra_fields"]["maxItems"] == 20
    assert schemas["Change"]["properties"]["reason"]["maxLength"] == 200
