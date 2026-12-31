"""OpenAPI 契約テスト。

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
from message_api.domain.api_client import ROUTES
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
OWNER = "owner-1"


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
        key: str | None = None,
        owner: str | None = OWNER,
        expect: int | None = None,
    ) -> tuple[int, Any]:
        params = dict(query or {})
        if owner is not None:
            params = {"owner_id": owner, **params}
        event = make_event(
            method,
            path,
            body=body,
            raw_body=raw_body,
            query=params or None,
            authorizer=None if anonymous else authorizer(**(auth or {})),
            headers=None if key is None else {"Idempotency-Key": key},
        )
        result = self.app.resolve(event, None)
        status = result["statusCode"]
        payload = json.loads(result["body"]) if result["body"] else None
        if expect is not None:
            assert status == expect, payload
        problems = check_response(
            SPEC, method, path, status, payload, result.get("multiValueHeaders")
        )
        assert problems == [], f"{method} {path} -> {status}: {problems}\n{payload}"
        return status, payload


@pytest.fixture
def client(table: Any) -> Client:  # noqa: F811
    return Client(create_app(make_dispatcher(table)))


def make_project(client: Client, **extra: Any) -> str:
    _, body = client.call("POST", "/v1/projects", body={"name": "夏祭り", **extra}, expect=201)
    return str(body["project_id"])


def make_event_in(client: Client, project_id: str, **extra: Any) -> str:
    _, body = client.call(
        "POST", f"/v1/projects/{project_id}/events", body={"name": "前夜祭", **extra}, expect=201
    )
    return str(body["event_id"])


# ---- 定義が実際の応答を表している ----


def test_ヘルスチェックとカタログの応答が定義に一致する(client: Client) -> None:
    client.call("GET", "/health", anonymous=True, owner=None, expect=200)
    _, platforms = client.call("GET", "/v1/platforms", owner=None, expect=200)
    assert [p["id"] for p in platforms["items"]] == ["x"]
    _, presets = client.call("GET", "/v1/style-presets", owner=None, expect=200)
    assert presets["items"][0]["is_default"] is True


def test_project_の_crud_の応答が定義に一致する(client: Client) -> None:
    _, created = client.call(
        "POST",
        "/v1/projects",
        body={"name": "夏祭り", "tags": ["Music", "#夏"], "info": {"会場": "中央公園"}},
        expect=201,
    )
    path = f"/v1/projects/{created['project_id']}"
    client.call("GET", path, expect=200)
    _, updated = client.call("PATCH", path, body={"name": "秋祭り", "tags": ["rock"]}, expect=200)
    assert updated["tags"] == ["rock"]
    _, page = client.call("GET", "/v1/projects", query={"tag": "rock", "limit": "1"}, expect=200)
    assert [p["project_id"] for p in page["items"]] == [created["project_id"]]
    client.call("DELETE", path, expect=204)
    client.call("GET", path, expect=404)


def test_event_の_crud_とタグ検索の応答が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    _, event = client.call(
        "POST",
        f"/v1/projects/{pid}/events",
        body={
            "name": "前夜祭",
            "starts_at": "2026-05-10T18:00:00+09:00",
            "ends_at": "2026-05-10T20:00:00+09:00",
            "tags": ["live"],
            "info": {"出演": "吹奏楽部"},
        },
        expect=201,
    )
    path = f"/v1/projects/{pid}/events/{event['event_id']}"
    client.call("GET", path, expect=200)
    _, cleared = client.call("PATCH", path, body={"ends_at": None}, expect=200)
    assert cleared["ends_at"] is None
    _, listed = client.call("GET", f"/v1/projects/{pid}/events", query={"tag": "live"}, expect=200)
    assert len(listed["items"]) == 1
    _, searched = client.call("GET", "/v1/events", query={"tag": "live"}, expect=200)
    assert [e["event_id"] for e in searched["items"]] == [event["event_id"]]
    client.call("DELETE", path, expect=204)


@pytest.mark.parametrize("with_event", [False, True], ids=["project", "event"])
def test_info_の応答が定義に一致する(client: Client, with_event: bool) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}"
    if with_event:
        base += f"/events/{make_event_in(client, pid)}"
    status, _ = client.call("PUT", f"{base}/info/会場", body={"value": "公園"}, expect=201)
    assert status == 201
    client.call("PUT", f"{base}/info/会場", body={"value": "広場"}, expect=200)
    client.call("PUT", f"{base}/info/参加費", body={"value": "無料"}, expect=201)
    _, listed = client.call("GET", f"{base}/info", expect=200)
    assert [i["key"] for i in listed["items"]] == ["会場", "参加費"]
    _, got = client.call("GET", f"{base}/info/会場", expect=200)
    assert got["value"] == "広場"
    client.call("DELETE", f"{base}/info/会場", expect=204)
    client.call("GET", f"{base}/info/会場", expect=404)


@pytest.mark.parametrize("with_event", [False, True], ids=["project", "event"])
def test_document_の応答が定義に一致する(client: Client, with_event: bool) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}"
    if with_event:
        base += f"/events/{make_event_in(client, pid)}"
    _, doc = client.call(
        "POST", f"{base}/documents", body={"title": "説明文", "body": "夏の祭りです"}, expect=201
    )
    path = f"{base}/documents/{doc['document_id']}"
    client.call("GET", path, expect=200)
    client.call("PATCH", path, body={"body": "秋の祭りです"}, expect=200)
    _, listed = client.call("GET", f"{base}/documents", expect=200)
    assert listed["items"][0]["body_length"] == 6
    client.call("DELETE", path, expect=204)


def test_生成_箇条書き_校正の応答と取得と履歴が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    client.call("PUT", f"/v1/projects/{pid}/info/会場", body={"value": "公園"}, expect=201)
    eid = make_event_in(client, pid, starts_at="2026-05-10T18:00:00+09:00")
    base = f"/v1/projects/{pid}/generation-jobs"
    _, generated = client.call(
        "POST",
        base,
        body=generate_body(
            event_id=eid, correlation_id="corr-1", reference_messages=[{"body": "手本"}]
        ),
        key="k-1",
        expect=200,
    )
    _, bullets = client.call(
        "POST",
        base,
        body={"instruction": "告知", "bullet_points": ["春", "音楽"], "candidate_count": 2},
        expect=200,
    )
    _, proof = client.call(
        "POST", base, body={"draft_message": "お知らせ\u3000\u3000です"}, expect=200
    )
    assert generated["reference_messages"][0]["method"] == "direct"
    assert generated["event_id"] == eid and generated["context"]["included_counts"]
    assert all(len(c["bullet_reflections"]) == 2 for c in bullets["candidates"])
    assert [c["kind"] for c in proof["candidates"][0]["changes"]] == ["notation"]
    for job in (generated, bullets, proof):
        _, got = client.call("GET", f"{base}/{job['job_id']}", expect=200)
        assert got["candidates"] == job["candidates"]
    _, page = client.call("GET", f"/v1/projects/{pid}/candidates", expect=200)
    assert len(page["items"]) == 3 + 2 + 1
    _, filtered = client.call(
        "GET",
        f"/v1/projects/{pid}/candidates",
        query={"event_id": eid, "platform": "x", "q": "告知", "limit": "2"},
        expect=200,
    )
    assert all(i["event_id"] == eid for i in filtered["items"])
    for kind, job in (("generate", generated), ("from_bullets", bullets), ("proofread", proof)):
        cid = job["candidates"][0]["candidate_id"]
        _, record = client.call("GET", f"/v1/projects/{pid}/candidates/{cid}", expect=200)
        assert record["generation_mode"] == kind


def test_警告つきの応答が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    eid = make_event_in(client, pid, starts_at="2025-04-01T10:00:00+09:00")
    base = f"/v1/projects/{pid}/generation-jobs"
    # 整合性の警告: 下書きの日付が Event の開始日と食い違う
    _, consistency = client.call(
        "POST",
        base,
        body={"draft_message": "4月2日に開催します", "event_id": eid},
        expect=200,
    )
    assert any(
        w["kind"] == "consistency" and w["consistency"]["target"] == "draft_message"
        for w in consistency["warnings"]
    )
    # context_truncated の警告（details を持つ）
    for number in range(4):
        client.call(
            "POST",
            f"/v1/projects/{pid}/documents",
            body={"title": f"資料{number}", "body": "あ" * 4_000},
            expect=201,
        )
    _, truncated = client.call("POST", base, body=generate_body(candidate_count=1), expect=200)
    assert truncated["context"]["truncated"] is True
    assert [w["kind"] for w in truncated["warnings"]] == ["context_truncated"]


def test_失敗した_job_の応答が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}/generation-jobs"
    _, failed = client.call(
        "POST", base, body=generate_body(instruction="[mock:too_long] 告知"), expect=422
    )
    assert failed["job_id"] is not None
    client.call("GET", f"{base}/{failed['job_id']}", expect=200)
    client.call("POST", base, body=generate_body(instruction="[mock:unavailable] 告知"), expect=503)


def test_再生成の応答が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}/generation-jobs"
    _, parent = client.call("POST", base, body=generate_body(), expect=200)
    request = {
        "instruction": "もっと短く",
        "candidate_id": parent["candidates"][0]["candidate_id"],
        "candidate_count": 2,
    }
    assert validate_against(SPEC, _schema("RegenerationRequest"), request) == []
    _, child = client.call(
        "POST", f"{base}/{parent['job_id']}/regenerations", body=request, key="r-1", expect=200
    )
    assert child["parent_job_id"] == parent["job_id"]
    client.call("POST", f"{base}/{parent['job_id']}/regenerations", body={}, expect=200)


def test_エラー応答が共通の形式で定義に一致する(client: Client) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}/generation-jobs"
    client.call("POST", base, body=generate_body(), anonymous=True, expect=401)
    client.call("POST", base, raw_body="{", expect=400)
    client.call("POST", base, body={**generate_body(), "candidate_count": 6}, expect=400)
    client.call("POST", base, body={**generate_body(), "platform": "nope"}, expect=400)
    client.call("POST", base, body={**generate_body(), "delivery_mode": "sync"}, expect=400)
    client.call("POST", base, body=generate_body(), owner=None, expect=400)
    client.call("POST", base, raw_body="x" * 262_145, expect=413)
    client.call("POST", base, body=generate_body(), key="e-5", expect=200)
    client.call("POST", base, body={**generate_body(), "instruction": "別"}, key="e-5", expect=409)
    client.call(
        "POST",
        base,
        body=generate_body(reference_messages=[{"candidate_id": "none"}]),
        expect=400,
    )
    client.call("GET", f"{base}/none", expect=404)
    client.call("GET", f"/v1/projects/{pid}/candidates/none", expect=404)
    client.call("GET", f"/v1/projects/{pid}/candidates", query={"limit": "0"}, expect=400)
    client.call("GET", "/v1/projects/prj_none", expect=404)
    client.call("POST", "/v1/projects", body={"name": ""}, expect=400)
    client.call("GET", "/v1/events", expect=400)
    client.call("PATCH", f"/v1/projects/{pid}", body={"unknown": 1}, expect=400)


def test_件数の上限超過は_422_で定義に一致する(client: Client) -> None:
    pid = make_project(client)
    for number in range(20):
        client.call(
            "POST",
            f"/v1/projects/{pid}/documents",
            body={"title": f"t{number}", "body": "本文"},
            expect=201,
        )
    _, body = client.call(
        "POST", f"/v1/projects/{pid}/documents", body={"title": "超過", "body": "本文"}, expect=422
    )
    assert body["error_code"] == "resource_limit_exceeded"


def test_1_日の上限超過は_429_で_quota_reset_at_を含み定義に一致する(client: Client) -> None:
    pid = make_project(client)
    base = f"/v1/projects/{pid}/generation-jobs"
    client.call("POST", base, body=generate_body(), auth={"daily_job_limit": "1"}, expect=200)
    _, body = client.call(
        "POST", base, body=generate_body(), auth={"daily_job_limit": "1"}, expect=429
    )
    assert "quota_reset_at" in body


def test_owner_削除の応答が定義に一致する(client: Client) -> None:
    pid = make_project(client)
    client.call("POST", f"/v1/projects/{pid}/generation-jobs", body=generate_body(), expect=200)
    client.call("DELETE", f"/v1/owners/{OWNER}", owner=None, expect=202)


def test_起動時の読み込み失敗の_503_が定義に一致する(table: Any) -> None:  # noqa: F811
    broken = Client(
        create_app(
            make_dispatcher(table, ssm=FakeSsm(missing=(ENVIRON["PLATFORMS_PARAMETER_NAME"],)))
        )
    )
    broken.call("GET", "/health", anonymous=True, owner=None, expect=503)
    broken.call("GET", "/v1/platforms", owner=None, expect=503)


# ---- リクエストの検証が定義の制約と同じ ----


def _schema(name: str) -> dict[str, Any]:
    return {"$ref": f"#/components/schemas/{name}"}


VALID_REQUESTS = [
    generate_body(),
    {"instruction": "告知", "bullet_points": ["春", "音楽"], "candidate_count": 2},
    {"draft_message": "お知らせ\u3000\u3000です"},
    generate_body(candidate_count=5, platform="x", max_length=100),
    generate_body(reference_messages=[{"body": "a"}]),
]

# 定義に違反するリクエスト（ハンドラも 400 で拒否しなければならない）
INVALID_REQUESTS = [
    generate_body(candidate_count=0),
    generate_body(candidate_count=6),
    generate_body(instruction=""),
    generate_body(instruction="あ" * 2001),
    generate_body(max_length=0),
    generate_body(unknown_field=1),
    generate_body(delivery_mode="sync"),
    generate_body(event_info={"event_name": "春"}),
    generate_body(reference_messages=[{"body": "a"}] * 6),
    generate_body(reference_messages=[{"body": "a", "candidate_id": "c"}]),
    {"instruction": "告知", "bullet_points": []},
    {"instruction": "告知", "bullet_points": ["a"] * 21},
    {"draft_message": ""},
    {"draft_message": "あ" * 5001},
]


@pytest.mark.parametrize("request_body", VALID_REQUESTS, ids=lambda b: json.dumps(b)[:40])
def test_定義に適合する生成のリクエストは受け付ける(
    client: Client, request_body: dict[str, Any]
) -> None:
    assert validate_against(SPEC, _schema("GenerationRequest"), request_body) == []
    pid = make_project(client)
    client.call("POST", f"/v1/projects/{pid}/generation-jobs", body=request_body, expect=200)


@pytest.mark.parametrize("request_body", INVALID_REQUESTS, ids=lambda b: json.dumps(b)[:40])
def test_定義に違反する生成のリクエストは拒否する(
    client: Client, request_body: dict[str, Any]
) -> None:
    assert validate_against(SPEC, _schema("GenerationRequest"), request_body) != []
    pid = make_project(client)
    status, body = client.call("POST", f"/v1/projects/{pid}/generation-jobs", body=request_body)
    assert status == 400, body
    assert body["error_code"] in {"invalid_request", "unsupported_value"}


# (スキーマ名, メソッド, パスの種類, 本文, 定義に適合するか)
RESOURCE_REQUESTS = [
    ("ProjectCreate", "POST", "projects", {"name": "x", "tags": ["a"], "info": {"k": "v"}}, True),
    ("ProjectCreate", "POST", "projects", {"tags": ["a"]}, False),
    ("ProjectCreate", "POST", "projects", {"name": "x" * 201}, False),
    (
        "ProjectCreate",
        "POST",
        "projects",
        {"name": "x", "tags": [f"t{i}" for i in range(21)]},
        False,
    ),
    ("ProjectCreate", "POST", "projects", {"name": "x", "extra": 1}, False),
    ("ProjectUpdate", "PATCH", "project", {"name": "y"}, True),
    ("ProjectUpdate", "PATCH", "project", {"name": None}, False),
    (
        "EventCreate",
        "POST",
        "events",
        {"name": "e", "starts_at": "2026-05-10T18:00:00+09:00"},
        True,
    ),
    ("EventCreate", "POST", "events", {"name": "e", "starts_at": 123}, False),
    ("EventUpdate", "PATCH", "event", {"starts_at": None}, True),
    ("EventUpdate", "PATCH", "event", {"name": ""}, False),
    ("DocumentCreate", "POST", "documents", {"title": "t", "body": "b"}, True),
    ("DocumentCreate", "POST", "documents", {"title": "t"}, False),
    ("DocumentCreate", "POST", "documents", {"title": "t", "body": "あ" * 10_001}, False),
    ("InfoPut", "PUT", "info", {"value": "v"}, True),
    ("InfoPut", "PUT", "info", {"value": ""}, False),
    ("InfoPut", "PUT", "info", {"value": "あ" * 2_001}, False),
]


@pytest.mark.parametrize(
    ("schema", "method", "kind", "body", "valid"),
    RESOURCE_REQUESTS,
    ids=[f"{r[0]}-{i}" for i, r in enumerate(RESOURCE_REQUESTS)],
)
def test_リソースのリクエストの検証が定義と同じ(
    client: Client, schema: str, method: str, kind: str, body: dict[str, Any], valid: bool
) -> None:
    assert (validate_against(SPEC, _schema(schema), body) == []) is valid
    pid = make_project(client)
    eid = make_event_in(client, pid)
    paths = {
        "projects": "/v1/projects",
        "project": f"/v1/projects/{pid}",
        "events": f"/v1/projects/{pid}/events",
        "event": f"/v1/projects/{pid}/events/{eid}",
        "documents": f"/v1/projects/{pid}/documents",
        "info": f"/v1/projects/{pid}/info/キー",
    }
    status, payload = client.call(method, paths[kind], body=body)
    if valid:
        assert status in (200, 201), payload
    else:
        assert status == 400, payload


# ---- 定義と ROUTES ----


def test_openapi_の_paths_と_routes_が一致する() -> None:
    from_spec = {
        (method.upper(), path)
        for path, item in SPEC["paths"].items()
        if path != "/health"
        for method in item
    }
    from_routes = {(method, path) for method, path, _ in ROUTES}
    assert from_spec == from_routes


# ---- 同一メジャーバージョンの中では追加だけ ----


def test_現在の定義は基準のスナップショットに対して追加だけの変更である() -> None:
    baseline = load_spec(BASELINE_PATH)
    assert breaking_changes(baseline, SPEC) == []


def test_基準のスナップショットと現在の定義のメジャーバージョンが同じ() -> None:
    baseline = load_spec(BASELINE_PATH)
    assert baseline["info"]["version"].split(".")[0] == SPEC["info"]["version"].split(".")[0] == "2"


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
        lambda s: s["components"]["schemas"]["GenerationRequest"].update(required=["venue"]),
        lambda s: s["components"]["schemas"]["ProjectCreate"]["required"].append("venue"),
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
        "生成のリクエストの必須の追加",
        "Project 作成の必須の追加",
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
