"""OpenAPI 3 定義の検証（構造、操作の一覧、列挙、上限と下限、バージョン）。"""

from pathlib import Path

import pytest
import yaml
from openapi_spec_validator import validate

from message_api.domain.api_client import ROUTES

SPEC_PATH = Path(__file__).resolve().parents[2] / "openapi" / "message-api-v1.yaml"

EXPECTED_OPERATIONS = {("/health", "get")} | {(path, method.lower()) for method, path, _ in ROUTES}

EXPECTED_ERROR_CODES = {
    "unauthorized",
    "forbidden",
    "invalid_request",
    "unsupported_value",
    "unknown_style_preset",
    "reference_not_found",
    "candidate_not_in_parent_job",
    "request_too_large",
    "not_found",
    "parent_job_not_succeeded",
    "idempotency_key_conflict",
    "concurrent_update",
    "resource_limit_exceeded",
    "length_limit_unmet",
    "no_new_candidate",
    "content_policy_violation",
    "content_check_unavailable",
    "model_unavailable",
    "rate_limit_exceeded",
    "daily_quota_exceeded",
    "timeout",
    "internal_error",
    "service_unavailable",
}


@pytest.fixture(scope="module")
def spec() -> dict:
    return yaml.safe_load(SPEC_PATH.read_text(encoding="utf-8"))


def test_仕様はOpenAPIとして妥当(spec: dict) -> None:
    validate(spec)


def test_バージョンは_2_0_0_以上で_説明に_v1_がurlの世代であると書いてある(spec: dict) -> None:
    assert spec["info"]["version"].split(".")[0] == "2"
    assert "URL の世代" in spec["info"]["description"]


def test_全パスと操作が_routes_と一致する(spec: dict) -> None:
    actual = {
        (path, method)
        for path, item in spec["paths"].items()
        for method in item
        if method in {"get", "post", "put", "delete", "patch"}
    }
    assert actual == EXPECTED_OPERATIONS
    assert len(ROUTES) == 37


def test_操作名は一意で_health以外のパスはv1で始まる(spec: dict) -> None:
    ids = [
        op["operationId"]
        for item in spec["paths"].values()
        for method, op in item.items()
        if method in {"get", "post", "put", "delete", "patch"}
    ]
    assert len(ids) == len(set(ids)) == 38
    for path in spec["paths"]:
        assert path == "/health" or path.startswith("/v1/")


def test_v1_の操作は_owner_id_を必須で受ける(spec: dict) -> None:
    for path, item in spec["paths"].items():
        for method, operation in item.items():
            if path in {"/health", "/v1/platforms", "/v1/style-presets", "/v1/owners/{owner_id}"}:
                continue
            refs = [p.get("$ref", "") for p in operation.get("parameters", [])]
            assert "#/components/parameters/OwnerId" in refs, f"{method} {path}"
    owner = spec["components"]["parameters"]["OwnerId"]
    assert (owner["in"], owner["required"]) == ("query", True)
    assert owner["schema"]["maxLength"] == 128


def test_idempotency_key_は生成と再生成のヘッダで任意(spec: dict) -> None:
    key = spec["components"]["parameters"]["IdempotencyKey"]
    assert (key["in"], key["name"], key["required"]) == ("header", "Idempotency-Key", False)
    assert key["schema"]["maxLength"] == 255
    for path in (
        "/v1/projects/{project_id}/generation-jobs",
        "/v1/projects/{project_id}/generation-jobs/{job_id}/regenerations",
    ):
        refs = [p["$ref"] for p in spec["paths"][path]["post"]["parameters"]]
        assert "#/components/parameters/IdempotencyKey" in refs


def test_校正の変更の種別は実装の列挙と同じ値になる(spec: dict) -> None:
    from message_api.domain.enums import ChangeKind

    enum = spec["components"]["schemas"]["ChangeKind"]["enum"]
    assert set(enum) == {kind.value for kind in ChangeKind}
    assert len(enum) == len(set(enum))


def test_検索結果の項目は実装の応答と同じ形になる(spec: dict) -> None:
    from datetime import UTC, datetime

    from message_api.app.candidate_query import _record_to_dict
    from message_api.app.ports import CandidateRecord
    from message_api.domain.enums import GenerationMode

    schemas = spec["components"]["schemas"]
    assert schemas["CandidatePage"]["properties"]["items"]["items"] == {
        "$ref": "#/components/schemas/CandidateSummary"
    }
    summary = schemas["CandidateSummary"]
    record = CandidateRecord(
        "c1", "j1", "p1", None, "本文", GenerationMode.GENERATE, "x", datetime.now(UTC)
    )
    fields = set(_record_to_dict(record))
    assert set(summary["properties"]) == fields
    assert set(summary["required"]) == fields


def test_エラーコードの列挙が過不足なく含まれる(spec: dict) -> None:
    from message_api.domain.enums import ErrorCode

    enum = spec["components"]["schemas"]["ErrorCode"]["enum"]
    assert set(enum) == EXPECTED_ERROR_CODES == {code.value for code in ErrorCode}
    assert len(enum) == len(set(enum))
    assert "（予約）" in spec["components"]["schemas"]["ErrorCode"]["description"]


def test_警告の種別の説明が実装の列挙を含む(spec: dict) -> None:
    from message_api.domain.enums import WarningKind

    description = spec["components"]["schemas"]["Warning"]["properties"]["kind"]["description"]
    for kind in WarningKind:
        assert kind.value in description


def test_廃止した入力は定義に残らない(spec: dict) -> None:
    schemas = spec["components"]["schemas"]
    for retired in ("EventInfo", "ProjectContext", "MessageType", "UrlPolicy", "DeliveryMode"):
        assert retired not in schemas
    request = schemas["GenerationRequest"]["properties"]
    for name in (
        "event_info",
        "project_context",
        "fixed_hashtags",
        "include_event_url",
        "content_instruction",
        "style_instruction",
        "owner_id",
        "idempotency_key",
        "generation_mode",
    ):
        assert name not in request
    assert schemas["GenerationRequest"]["additionalProperties"] is False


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


def test_result_envelopeが設計の項目を持つ(spec: dict) -> None:
    props = spec["components"]["schemas"]["ResultEnvelope"]["properties"]
    expected = {
        "job_id",
        "parent_job_id",
        "project_id",
        "event_id",
        "status",
        "generation_mode",
        "platform",
        "instruction",
        "style_parameters",
        "proofread_level",
        "reference_messages",
        "candidates",
        "warnings",
        "context",
        "error",
        "correlation_id",
        "created_at",
        "updated_at",
    }
    assert set(props) == expected
    assert props["created_at"]["format"] == "date-time"
    context = spec["components"]["schemas"]["Context"]
    assert set(context["required"]) == {
        "budget_chars",
        "used_chars",
        "truncated",
        "included_counts",
        "truncated_items",
        "omitted_items",
    }


def test_生成操作が設計のステータスを返し429はretry_afterを持つ(spec: dict) -> None:
    for path in (
        "/v1/projects/{project_id}/generation-jobs",
        "/v1/projects/{project_id}/generation-jobs/{job_id}/regenerations",
    ):
        codes = set(spec["paths"][path]["post"]["responses"])
        assert {"200", "202", "400", "401", "403", "404", "409", "413", "422"} <= codes
        assert {"429", "503", "504"} <= codes
    too_many = spec["components"]["responses"]["TooManyRequests"]
    assert "Retry-After" in too_many["headers"]


def test_作成と削除と_info_の成功ステータス(spec: dict) -> None:
    paths = spec["paths"]
    assert "201" in paths["/v1/projects"]["post"]["responses"]
    assert "204" in paths["/v1/projects/{project_id}"]["delete"]["responses"]
    put = paths["/v1/projects/{project_id}/info/{key}"]["put"]["responses"]
    assert {"200", "201", "422"} <= set(put)
    assert "202" in paths["/v1/owners/{owner_id}"]["delete"]["responses"]


def test_同時の書き込みと競合しうる削除は_409_を持つ(spec: dict) -> None:
    """Project・Event・Info の削除は、同じ項目を含むトランザクションと競合しうる（要件 16.6）。"""
    paths = spec["paths"]
    for path in (
        "/v1/projects/{project_id}",
        "/v1/projects/{project_id}/events/{event_id}",
        "/v1/projects/{project_id}/info/{key}",
        "/v1/projects/{project_id}/events/{event_id}/info/{key}",
    ):
        assert "409" in paths[path]["delete"]["responses"], path
    assert "503" in paths["/v1/owners/{owner_id}"]["delete"]["responses"]


def test_入力の上限と下限が設計の値になっている(spec: dict) -> None:
    schemas = spec["components"]["schemas"]
    request = schemas["GenerationRequest"]["properties"]
    assert request["instruction"]["maxLength"] == 2000
    assert request["draft_message"]["maxLength"] == 5000
    assert (request["candidate_count"]["minimum"], request["candidate_count"]["maximum"]) == (1, 5)
    assert (request["bullet_points"]["minItems"], request["bullet_points"]["maxItems"]) == (1, 20)
    assert request["bullet_points"]["items"]["maxLength"] == 200
    assert request["reference_messages"]["maxItems"] == 5
    assert request["max_length"]["minimum"] == 1
    assert schemas["ReferenceMessageInput"]["properties"]["body"]["maxLength"] == 5000
    assert schemas["RegenerationRequest"]["properties"]["instruction"]["maxLength"] == 2000
    assert schemas["ProjectCreate"]["properties"]["name"]["maxLength"] == 200
    assert schemas["Tags"]["maxItems"] == 20
    assert schemas["Tags"]["items"]["maxLength"] == 50
    assert schemas["InfoMap"]["maxProperties"] == 50
    assert schemas["InfoPut"]["properties"]["value"]["maxLength"] == 2000
    assert schemas["DocumentCreate"]["properties"]["body"]["maxLength"] == 10_000
    assert schemas["DocumentCreate"]["properties"]["title"]["maxLength"] == 200
    assert schemas["Change"]["properties"]["reason"]["maxLength"] == 200
    limit = spec["components"]["parameters"]["Limit"]["schema"]
    assert (limit["minimum"], limit["maximum"], limit["default"]) == (1, 100, 50)
    assert schemas["Context"]["properties"]["budget_chars"]["description"].count("12,000") == 1
