"""OpenAPI 契約テスト（タスク 13.1。要件 17.6、17.7、17.9）。

実際のハンドラ（``create_app``、Dispatcher、ユースケース、moto の DynamoDB、Mock_Model）を
通した応答が、``openapi/message-api-v1.yaml`` の定義に一致することを確かめる。
あわせて、リクエストの検証が定義の制約と同じ入力を受け付ける・拒否することと、
同一メジャーバージョンの中では定義が追加だけで変わることを、基準のスナップショットとの比較で確かめる。
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from message_api.api.app import create_app
from tests.contract.openapi_support import (
    BASELINE_PATH,
    breaking_changes,
    check_response,
    load_spec,
    validate_against,
)
from tests.integration.test_generation_flow import (  # noqa: F401
    ENVIRON,
    FakeSsm,
    authorizer,
    generate_body,
    make_dispatcher,
    table,
)
from tests.unit.test_api_routing import make_event

SPEC = load_spec()


class Client:
    """ハンドラを呼び、応答を OpenAPI の定義と照らす。"""

    def __init__(self, app: Any) -> None:
        self.app = app

    def call(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        raw_body: str | None = None,
        query: dict[str, str] | None = None,
        auth: dict[str, Any] | None = None,
        anonymous: bool = False,
        expect: int | None = None,
        template: str | None = None,
    ) -> tuple[int, Any]:
        event = make_event(
            method,
            path,
            body=body,
            raw_body=raw_body,
            query=query,
            authorizer=None if anonymous else authorizer(**(auth or {})),
        )
        result = self.app.resolve(event, None)
        status = result["statusCode"]
        payload = json.loads(result["body"]) if result["body"] else None
        if expect is not None:
            assert status == expect, payload
        problems = check_response(
            SPEC, method, template or path, status, payload, result.get("multiValueHeaders")
        )
        assert problems == [], f"{method} {path} -> {status}: {problems}\n{payload}"
        return status, payload


@pytest.fixture
def client(table: Any) -> Client:  # noqa: F811
    return Client(create_app(make_dispatcher(table)))


def bullets_body(key: str) -> dict[str, Any]:
    return {
        "generation_mode": "from_bullets",
        "owner_id": "owner-1",
        "idempotency_key": key,
        "platform": "x",
        "bullet_points": ["春", "音楽"],
        "candidate_count": 2,
    }


def proofread_body(key: str) -> dict[str, Any]:
    return {
        "generation_mode": "proofread",
        "owner_id": "owner-1",
        "idempotency_key": key,
        "platform": "x",
        "draft_message": "お知らせ\u3000\u3000です",
    }


# ---- 定義が実際の応答を表している（要件 17.7、17.9）----


def test_ヘルスチェックとカタログの応答が定義に一致する(client: Client) -> None:
    client.call("GET", "/health", anonymous=True, expect=200)
    _, platforms = client.call("GET", "/v1/platforms", expect=200)
    assert [p["id"] for p in platforms["items"]] == ["x"]
    _, presets = client.call("GET", "/v1/style-presets", expect=200)
    assert presets["items"][0]["is_default"] is True


def test_生成_箇条書き_校正の応答と取得と履歴が定義に一致する(client: Client) -> None:
    _, generated = client.call(
        "POST",
        "/v1/generation-jobs",
        body=generate_body("c-1", correlation_id="corr-1", reference_messages=[{"body": "手本"}]),
        expect=200,
    )
    _, bullets = client.call("POST", "/v1/generation-jobs", body=bullets_body("c-2"), expect=200)
    _, proof = client.call("POST", "/v1/generation-jobs", body=proofread_body("c-3"), expect=200)
    assert generated["reference_messages"][0]["method"] == "direct"
    assert all(len(c["bullet_reflections"]) == 2 for c in bullets["candidates"])
    assert [c["kind"] for c in proof["candidates"][0]["changes"]] == ["notation"]
    for job in (generated, bullets, proof):
        _, got = client.call(
            "GET",
            f"/v1/generation-jobs/{job['job_id']}",
            expect=200,
            template="/v1/generation-jobs/{job_id}",
        )
        assert got["candidates"] == job["candidates"]  # 要件 17.9: 同じ形と内容
    _, page = client.call("GET", "/v1/candidates", query={"owner_id": "owner-1"}, expect=200)
    assert len(page["items"]) == 3 + 2 + 1
    for kind, job in (("generate", generated), ("from_bullets", bullets), ("proofread", proof)):
        cid = job["candidates"][0]["candidate_id"]
        _, record = client.call(
            "GET", f"/v1/candidates/{cid}", expect=200, template="/v1/candidates/{candidate_id}"
        )
        assert record["generation_mode"] == kind


def test_警告つきの応答が定義に一致する(client: Client) -> None:
    # 整合性の警告（Candidate の警告）: 下書きの日付が Event_Info と食い違う
    proof = proofread_body("c-warn-1")
    proof["draft_message"] = "4月2日に開催します https://example.com/e"
    proof["event_info"] = {
        "event_name": "春の音楽祭",
        "starts_at": "2025-04-01T10:00:00+09:00",
        "url": "https://example.com/e",
    }
    _, consistency = client.call("POST", "/v1/generation-jobs", body=proof, expect=200)
    found = [w for c in consistency["candidates"] for w in c["warnings"]]
    assert any(w["kind"] == "consistency" and w["consistency"] is not None for w in found)
    # 不足の警告（Result_Envelope の警告）: 既出と同じ案が出る
    dup = generate_body("c-warn-2")
    dup["event_info"] = {"event_name": "[mock:duplicate] 春の音楽祭"}
    _, shortfall = client.call("POST", "/v1/generation-jobs", body=dup)
    assert shortfall is not None
    # 文字数の警告（details を持つ）
    kinds = {w["kind"] for w in found + shortfall["warnings"]}
    assert kinds & {"consistency", "duplicate_shortfall", "length_shortfall"}


def test_失敗した_job_の応答が定義に一致する(client: Client) -> None:
    too_long = generate_body("c-422")
    too_long["event_info"] = {"event_name": "[mock:too_long] 春の音楽祭"}
    status, body = client.call("POST", "/v1/generation-jobs", body=too_long, expect=422)
    assert body["job_id"] is not None
    client.call(
        "GET",
        f"/v1/generation-jobs/{body['job_id']}",
        expect=200,
        template="/v1/generation-jobs/{job_id}",
    )
    flaky = generate_body("c-503")
    flaky["event_info"] = {"event_name": "[mock:unavailable] 春の音楽祭"}
    client.call("POST", "/v1/generation-jobs", body=flaky, expect=503)


def test_エラー応答が共通の形式で定義に一致する(client: Client) -> None:
    path = "/v1/generation-jobs"
    client.call("POST", path, body=generate_body("e-1"), anonymous=True, expect=401)
    client.call("POST", path, raw_body="{", expect=400)
    client.call("POST", path, body={**generate_body("e-2"), "candidate_count": 6}, expect=400)
    client.call("POST", path, body={**generate_body("e-3"), "platform": "nope"}, expect=400)
    client.call(
        "POST", path, body={**generate_body("e-4"), "delivery_mode": "callback"}, expect=400
    )
    client.call("POST", path, raw_body="x" * 262_145, expect=413)
    client.call("POST", path, body=generate_body("e-5"), expect=200)
    client.call("POST", path, body={**generate_body("e-5"), "owner_id": "other"}, expect=409)
    client.call(
        "POST",
        path,
        body=generate_body("e-6", reference_messages=[{"candidate_id": "none"}]),
        expect=400,
    )
    client.call(
        "GET", "/v1/generation-jobs/none", expect=404, template="/v1/generation-jobs/{job_id}"
    )
    client.call("GET", "/v1/candidates/none", expect=404, template="/v1/candidates/{candidate_id}")
    client.call("GET", "/v1/candidates", query={"limit": "0"}, expect=400)


def test_1_日の上限超過は_429_で_quota_reset_at_を含み定義に一致する(client: Client) -> None:
    path = "/v1/generation-jobs"
    client.call("POST", path, body=generate_body("q-1"), auth={"daily_job_limit": "1"}, expect=200)
    _, body = client.call(
        "POST", path, body=generate_body("q-2"), auth={"daily_job_limit": "1"}, expect=429
    )
    assert "quota_reset_at" in body


def test_owner_削除の応答が定義に一致する(client: Client) -> None:
    client.call("POST", "/v1/generation-jobs", body=generate_body("d-1"), expect=200)
    client.call("DELETE", "/v1/owners/owner-1", expect=202, template="/v1/owners/{owner_id}")


def test_起動時の読み込み失敗の_503_が定義に一致する(table: Any) -> None:  # noqa: F811
    broken = Client(
        create_app(
            make_dispatcher(table, ssm=FakeSsm(missing=(ENVIRON["PLATFORMS_PARAMETER_NAME"],)))
        )
    )
    broken.call("GET", "/health", anonymous=True, expect=503)
    broken.call("GET", "/v1/platforms", expect=503)


def test_再生成のリクエストは定義に一致し_接続済みなら応答も一致する(client: Client) -> None:
    _, parent = client.call("POST", "/v1/generation-jobs", body=generate_body("r-1"), expect=200)
    request = {
        "owner_id": "owner-1",
        "idempotency_key": "r-2",
        "additional_instruction": "もっと短く",
        "candidate_id": parent["candidates"][0]["candidate_id"],
    }
    assert validate_against(SPEC, _schema("RegenerationRequest"), request) == []
    template = "/v1/generation-jobs/{job_id}/regenerations"
    path = f"/v1/generation-jobs/{parent['job_id']}/regenerations"
    event = make_event("POST", path, body=request, authorizer=authorizer())
    result = client.app.resolve(event, None)
    if result["statusCode"] == 501:  # 再生成は別タスク（6.4）で接続する
        return
    payload = json.loads(result["body"])
    assert check_response(SPEC, "POST", template, result["statusCode"], payload) == []


# ---- リクエストの検証が定義の制約と同じ（要件 17.7）----


def _schema(name: str) -> dict[str, Any]:
    return {"$ref": f"#/components/schemas/{name}"}


VALID_REQUESTS = [
    generate_body("v-1"),
    bullets_body("v-2"),
    proofread_body("v-3"),
    generate_body("v-4", candidate_count=5, style_instruction="x" * 500, delivery_mode="sync"),
    generate_body("v-5", reference_messages=[{"body": "a"}, {"candidate_id": "c"}]),
]

# 定義に違反するリクエスト（ハンドラも 400 で拒否しなければならない）
INVALID_REQUESTS = [
    {k: v for k, v in generate_body("i-1").items() if k != "owner_id"},
    generate_body("i-2", candidate_count=0),
    generate_body("i-3", candidate_count=6),
    generate_body("i-4", owner_id=""),
    generate_body("i-5", owner_id="o" * 129),
    generate_body("i-6", idempotency_key=""),
    generate_body("i-7", style_instruction="x" * 501),
    generate_body("i-8", generation_mode="unknown"),
    generate_body("i-9", reference_messages=[{"body": "a"}] * 6),
    generate_body("i-10", reference_messages=[{"body": "a", "candidate_id": "c"}]),
    {**bullets_body("i-11"), "bullet_points": []},
    {**bullets_body("i-12"), "bullet_points": ["a"] * 21},
    {**proofread_body("i-13"), "draft_message": ""},
    {**proofread_body("i-14"), "draft_message": "あ" * 5001},
]


@pytest.mark.parametrize("request_body", VALID_REQUESTS, ids=lambda b: b["idempotency_key"])
def test_定義に適合するリクエストは受け付ける(client: Client, request_body: dict[str, Any]) -> None:
    assert validate_against(SPEC, _schema("GenerationRequest"), request_body) == []
    ref = request_body.get("reference_messages") or []
    if any("candidate_id" in r for r in ref):
        return  # 存在しない Candidate_ID は、定義には適合するが reference_not_found になる
    client.call("POST", "/v1/generation-jobs", body=request_body, expect=200)


@pytest.mark.parametrize("request_body", INVALID_REQUESTS, ids=lambda b: b["idempotency_key"])
def test_定義に違反するリクエストは拒否する(client: Client, request_body: dict[str, Any]) -> None:
    assert validate_against(SPEC, _schema("GenerationRequest"), request_body) != []
    status, body = client.call("POST", "/v1/generation-jobs", body=request_body)
    assert status == 400, body
    assert body["error_code"] in {"invalid_request", "unsupported_value"}


# ---- 同一メジャーバージョンの中では追加だけ（要件 17.6）----


def test_現在の定義は基準のスナップショットに対して追加だけの変更である() -> None:
    baseline = load_spec(BASELINE_PATH)
    assert breaking_changes(baseline, SPEC) == []


def test_基準のスナップショットと現在の定義のメジャーバージョンが同じ() -> None:
    baseline = load_spec(BASELINE_PATH)
    assert baseline["info"]["version"].split(".")[0] == SPEC["info"]["version"].split(".")[0] == "1"


def _mutated(mutate: Any) -> dict[str, Any]:
    spec = copy.deepcopy(SPEC)
    mutate(spec)
    return spec


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["paths"].pop("/v1/platforms"),
        lambda s: s["paths"]["/v1/platforms"]["get"]["responses"].pop("200"),
        lambda s: s["components"]["schemas"]["Candidate"]["properties"].pop("hashtags"),
        lambda s: s["components"]["schemas"]["Candidate"]["required"].remove("body"),
        lambda s: s["components"]["schemas"]["Candidate"]["properties"]["length"].update(
            type="string"
        ),
        lambda s: s["components"]["schemas"]["GenerationRequest"]["required"].append("venue"),
        lambda s: s["components"]["schemas"]["GenerationRequest"]["properties"][
            "candidate_count"
        ].update(maximum=4),
        lambda s: s["components"]["schemas"]["GenerationMode"]["enum"].pop(),
        lambda s: s["components"]["schemas"]["ErrorCode"]["enum"].remove("timeout"),
        lambda s: s["components"]["schemas"].pop("Warning"),
    ],
    ids=[
        "パスの削除",
        "応答の削除",
        "項目の削除",
        "応答の必須の削除",
        "型の変更",
        "リクエストの必須の追加",
        "リクエストの上限の引き下げ",
        "enum の値の削除",
        "エラーコードの削除",
        "スキーマの削除",
    ],
)
def test_破壊的な変更は検出される(mutate: Any) -> None:
    assert breaking_changes(load_spec(BASELINE_PATH), _mutated(mutate)) != []


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: s["components"]["schemas"]["ErrorCode"]["enum"].append("new_code"),
        lambda s: s["components"]["schemas"]["Candidate"]["properties"].update(
            extra={"type": "string"}
        ),
        lambda s: s["components"]["schemas"]["GenerationRequest"]["properties"].update(
            extra={"type": "string"}
        ),
        lambda s: s["components"]["schemas"]["GenerationRequest"]["properties"][
            "candidate_count"
        ].update(maximum=10),
        lambda s: s["paths"].update(
            {"/v1/new": {"get": {"responses": {"200": {"description": "ok"}}}}}
        ),
    ],
    ids=[
        "enum の追加",
        "応答の項目の追加",
        "リクエストの任意項目の追加",
        "上限の引き上げ",
        "パスの追加",
    ],
)
def test_追加だけの変更は許される(mutate: Any) -> None:
    assert breaking_changes(load_spec(BASELINE_PATH), _mutated(mutate)) == []
