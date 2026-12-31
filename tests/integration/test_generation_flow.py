"""生成・校正（POST /v1/generation-jobs）の端から端のテスト（タスク 6.3）。

Lambda の入口（``create_app``）から、Dispatcher、ユースケース、moto の DynamoDB、Mock_Model までを
通す。SSM と Secrets Manager は、値を返すだけの偽のクライアントにする。
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from io import StringIO
from typing import Any

import boto3
import pytest

from message_api.api.app import create_app
from message_api.api.dispatcher import CallerContext
from message_api.api.handler import build_dispatcher
from message_api.api.validation import (
    GenerationRequest,
    RegenerationRequest,
    validate_generation_request,
)
from message_api.app.catalog import build_validation_context
from message_api.app.job_creation import GenerationJobService, JobServiceConfig, parse_sync_timeout
from message_api.app.model_ports import GenerationModel, ModelOutput, Prompt
from message_api.domain.enums import ErrorCode, JobStatus
from message_api.domain.errors import ApiError, build_error
from message_api.domain.models import Scope
from message_api.infra.idempotency_store import DynamoIdempotencyStore, idem_partition_key
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.mock_model import MockGenerationModel
from message_api.infra.project_repository import DynamoProjectRepository
from message_api.infra.quota_store import DynamoQuotaStore
from message_api.infra.ssm_catalog import SsmCatalogSource
from message_api.observability import configure_logging
from tests.integration.job_support import TABLE_NAME, table  # noqa: F401
from tests.unit.test_api_routing import ALL_ALLOWED, make_event

PLATFORMS = {
    "platforms": [
        {
            "id": "x",
            "display_name": "X",
            "profile": {
                "max_length": 280,
                "counting_method": "weighted",
                "max_hashtags": 5,
                "url_counting": "fixed_23",
            },
        }
    ]
}
STYLE_PRESETS = {
    "style_presets": [
        {
            "id": "standard",
            "display_name": "標準",
            "description": "標準",
            "style_parameters": {
                "tone": "friendly",
                "writing_style": "polite",
                "length": "medium",
                "emoji_amount": "few",
                "hashtag_count": 3,
                "output_language": "ja",
            },
            "default": True,
        }
    ]
}
ENVIRON = {
    "TABLE_NAME": TABLE_NAME,
    "MESSAGE_API_ENV": "dev",
    "MODEL_ID_PARAMETER_NAME": "/message-api/dev/model-id",
    "PLATFORMS_PARAMETER_NAME": "/message-api/dev/platforms",
    "STYLE_PRESETS_PARAMETER_NAME": "/message-api/dev/style-presets",
    "SYNC_TIMEOUT_SECONDS": "25",
    "MESSAGE_API_MODEL_ID": "model-x",
    "MESSAGE_API_MODEL": "mock",
    "CLIENT_CREDENTIALS_SECRET_ARN": "arn:aws:secretsmanager:ap-northeast-1:111111111111:secret:s",
}


class FakeSsm:
    """決まった値を返す SSM のクライアント。``missing`` に入れた名前は読めない。"""

    def __init__(self, missing: tuple[str, ...] = ()) -> None:
        self.values = {
            ENVIRON["MODEL_ID_PARAMETER_NAME"]: "model-x",
            ENVIRON["PLATFORMS_PARAMETER_NAME"]: json.dumps(PLATFORMS),
            ENVIRON["STYLE_PRESETS_PARAMETER_NAME"]: json.dumps(STYLE_PRESETS),
        }
        self.missing = missing

    def get_parameter(self, Name: str, WithDecryption: bool = False) -> dict[str, Any]:  # noqa: N803
        if Name in self.missing:
            raise RuntimeError("読めない")
        return {"Parameter": {"Value": self.values[Name]}}


class FakeSecrets:
    def get_secret_value(self, SecretId: str) -> dict[str, Any]:  # noqa: N803
        return {"SecretString": "dummy-secret-value"}


class CountingModel:
    """Mock_Model を呼び出し回数つきで包む。``gate`` を渡すと、開くまで生成を止める。"""

    def __init__(self, gate: threading.Event | None = None) -> None:
        self.inner = MockGenerationModel()
        self.calls = 0
        self.gate = gate

    def generate(self, prompt: Prompt, n: int) -> ModelOutput:
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(timeout=30)
        return self.inner.generate(prompt, n)


OWNER = "owner-1"


def authorizer(**extra: Any) -> dict[str, Any]:
    return {"api_client_id": "client-1", "allowed_operations": ALL_ALLOWED, **extra}


def make_dispatcher(table: Any, model: GenerationModel | None = None, **kwargs: Any) -> Any:  # noqa: F811
    resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
    return build_dispatcher(
        {**ENVIRON, **kwargs.pop("environ", {})},
        ssm_client=kwargs.pop("ssm", FakeSsm()),
        secrets_client=FakeSecrets(),
        dynamodb=resource,
        model=model,
    )


def call(
    app: Any,
    method: str,
    path: str,
    body: Any = None,
    *,
    owner: str = OWNER,
    query: dict[str, str] | None = None,
    key: str | None = None,
    **auth: Any,
) -> tuple[int, Any]:
    headers = {} if key is None else {"Idempotency-Key": key}
    event = make_event(
        method,
        path,
        body=body,
        query={"owner_id": owner, **(query or {})},
        authorizer=authorizer(**auth),
        headers=headers,
    )
    result = app.resolve(event, None)
    text = result["body"]
    return result["statusCode"], (json.loads(text) if text else None)


def new_project(app: Any, name: str = "春の音楽祭", **kwargs: Any) -> str:
    status, body = call(app, "POST", "/v1/projects", {"name": name}, **kwargs)
    assert status == 201
    return str(body["project_id"])


def new_event(app: Any, project_id: str, name: str = "前夜祭", **extra: Any) -> str:
    status, body = call(app, "POST", f"/v1/projects/{project_id}/events", {"name": name, **extra})
    assert status == 201
    return str(body["event_id"])


def put_info(app: Any, project_id: str, key: str, value: str, event_id: str | None = None) -> None:
    base = f"/v1/projects/{project_id}" + (f"/events/{event_id}" if event_id else "")
    status, _ = call(app, "PUT", f"{base}/info/{key}", {"value": value})
    assert status in (200, 201)


def post(
    app: Any,
    project_id: str,
    body: dict[str, Any],
    key: str | None = None,
    **kwargs: Any,
) -> tuple[int, dict[str, Any]]:
    return call(app, "POST", f"/v1/projects/{project_id}/generation-jobs", body, key=key, **kwargs)


def get(app: Any, path: str, **kwargs: Any) -> tuple[int, Any]:
    return call(app, "GET", path, **kwargs)


def generate_body(**extra: Any) -> dict[str, Any]:
    return {"instruction": "音楽祭の開催を告知する", **extra}


@pytest.fixture
def app(table: Any) -> Any:  # noqa: F811
    return create_app(make_dispatcher(table))


@pytest.fixture
def pid(app: Any) -> str:
    return new_project(app)


def test_生成は_200_で候補を返し_取得と履歴が同じ内容になる(app: Any, pid: str) -> None:
    status, body = post(app, pid, generate_body(correlation_id="corr-1"))
    assert status == 200
    assert body["status"] == "succeeded"
    assert body["correlation_id"] == "corr-1"
    assert (body["project_id"], body["event_id"]) == (pid, None)
    assert body["instruction"] == "音楽祭の開催を告知する"
    assert len(body["candidates"]) == 3
    assert all("春の音楽祭" in c["body"] for c in body["candidates"])
    # Job_ID による取得は、同期レスポンスと同じ件数・順序・内容（要件 2.11、17.9）
    got_status, got = get(app, f"/v1/projects/{pid}/generation-jobs/{body['job_id']}")
    assert got_status == 200
    assert got["candidates"] == body["candidates"]
    assert got["warnings"] == body["warnings"]
    assert got["context"] == body["context"]
    # 生成履歴に現れ、1 件取得もできる（要件 8.12）
    _, page = get(app, f"/v1/projects/{pid}/candidates")
    assert {i["candidate_id"] for i in page["items"]} == {
        c["candidate_id"] for c in body["candidates"]
    }
    first = body["candidates"][0]["candidate_id"]
    one_status, one = get(app, f"/v1/projects/{pid}/candidates/{first}")
    assert one_status == 200 and one["job_id"] == body["job_id"]


def test_context_の件数と切り詰めが応答の_context_に出る(app: Any, pid: str) -> None:
    put_info(app, pid, "会場", "中央公園")
    put_info(app, pid, "参加費", "無料")
    event_id = new_event(app, pid, starts_at="2026-05-10T19:00:00+09:00")
    put_info(app, pid, "出演", "吹奏楽部", event_id)
    status, body = post(app, pid, generate_body(event_id=event_id, candidate_count=1))
    assert status == 200
    context = body["context"]
    assert context["included_counts"]["project_info"] == 2
    assert context["included_counts"]["event_info"] == 1
    assert context["truncated"] is False and context["budget_chars"] == 12_000
    # Mock_Model は、本文の先頭に Context の件数と切り詰めの有無を付ける
    assert body["candidates"][0]["body"].startswith("[ctx p=2 e=1 pd=0 ed=0 t=0]")
    assert body["event_id"] == event_id
    assert not [w for w in body["warnings"] if w["kind"] == "context_truncated"]


def test_context_が予算を超えると_警告_context_truncated_が出る(app: Any, pid: str) -> None:
    for number in range(4):
        status, _ = call(
            app,
            "POST",
            f"/v1/projects/{pid}/documents",
            {"title": f"資料{number}", "body": "あ" * 4_000},
        )
        assert status == 201
    status, body = post(app, pid, generate_body(candidate_count=1))
    assert status == 200
    context = body["context"]
    assert context["truncated"] is True
    assert context["used_chars"] <= context["budget_chars"]
    assert context["truncated_items"] or context["omitted_items"]
    warnings = [w for w in body["warnings"] if w["kind"] == "context_truncated"]
    assert len(warnings) == 1
    assert warnings[0]["details"]["truncated"] is True
    assert body["candidates"][0]["body"].startswith("[ctx p=0 e=0 pd=")
    assert "t=1]" in body["candidates"][0]["body"]


def test_同じキーと内容の再送は_生成せずに同じ結果を返す(table: Any) -> None:  # noqa: F811
    model = CountingModel()
    app = create_app(make_dispatcher(table, model))
    pid = new_project(app)
    first_status, first = post(app, pid, generate_body(), key="k-replay")
    second_status, second = post(app, pid, generate_body(), key="k-replay")
    assert (first_status, second_status) == (200, 200)
    assert second["job_id"] == first["job_id"]
    assert second["candidates"] == first["candidates"]
    assert model.calls == 1


def test_idempotency_key_がなければ_再送の判定をしない(table: Any) -> None:  # noqa: F811
    model = CountingModel()
    app = create_app(make_dispatcher(table, model))
    pid = new_project(app)
    _, first = post(app, pid, generate_body())
    _, second = post(app, pid, generate_body())
    assert second["job_id"] != first["job_id"]
    assert model.calls == 2
    items = table.scan()["Items"]
    assert not [i for i in items if i["PK"].startswith("CLIENT#client-1#IDEM#")]


def test_同じキーで内容が違うと_409_別の_project_でも_409(app: Any, pid: str) -> None:
    post(app, pid, generate_body(), key="k-conflict")
    status, body = post(app, pid, generate_body(platform="x", candidate_count=2), key="k-conflict")
    assert status == 409
    assert body["error_code"] == "idempotency_key_conflict"
    assert body["retryable"] is False
    assert body["job_id"] is None
    other = new_project(app, name="別の企画")
    status, body = post(app, other, generate_body(), key="k-conflict")
    assert (status, body["error_code"]) == (409, "idempotency_key_conflict")


def test_項目の並び順だけが違う再送は_同じ内容として扱う(app: Any, pid: str) -> None:
    body = generate_body(candidate_count=2, platform="x")
    reordered = dict(reversed(list(body.items())))
    _, first = post(app, pid, body, key="k-order")
    status, second = post(app, pid, reordered, key="k-order")
    assert status == 200
    assert second["job_id"] == first["job_id"]


def test_failed_の再送は_retryable_false_なら同じエラー_true_なら新しい試行(
    app: Any, pid: str
) -> None:
    too_long = generate_body(instruction="[mock:too_long] 告知する")
    first_status, first = post(app, pid, too_long, key="k-too-long")
    again_status, again = post(app, pid, too_long, key="k-too-long")
    assert (first_status, first["error_code"]) == (422, "length_limit_unmet")
    assert (again_status, again["error_code"], again["job_id"]) == (
        422,
        "length_limit_unmet",
        first["job_id"],
    )
    flaky = generate_body(instruction="[mock:unavailable] 告知する")
    _, one = post(app, pid, flaky, key="k-flaky")
    status, two = post(app, pid, flaky, key="k-flaky")
    assert (one["error_code"], one["retryable"]) == ("model_unavailable", True)
    assert status == 503 and two["job_id"] != one["job_id"]  # 新しい試行（要件 15.6）


def test_失敗した_job_は取得でも同じエラーと空の候補になる(app: Any, pid: str) -> None:
    _, failed = post(app, pid, generate_body(instruction="[mock:too_long] 告知する"))
    _, got = get(app, f"/v1/projects/{pid}/generation-jobs/{failed['job_id']}")
    assert got["status"] == "failed"
    assert got["candidates"] == []
    assert got["error"]["error_code"] == failed["error_code"] == "length_limit_unmet"
    assert got["error"]["retryable"] is failed["retryable"] is False


def test_校正は変更一覧つきの_candidate_を_1_件返す(app: Any, pid: str) -> None:
    status, body = post(app, pid, {"draft_message": "お知らせ\u3000\u3000です"})
    assert status == 200
    assert body["generation_mode"] == "proofread"
    assert body["proofread_level"] == "standard"
    assert body["instruction"] is None
    [candidate] = body["candidates"]
    assert candidate["body"] == "お知らせ\u3000です"
    assert [c["kind"] for c in candidate["changes"]] == ["notation"]


def test_校正でも_instruction_を方針として渡せる(app: Any, pid: str) -> None:
    status, body = post(
        app, pid, {"draft_message": "お知らせです", "instruction": "語尾は変えない"}
    )
    assert status == 200
    assert body["instruction"] == "語尾は変えない"


def test_箇条書きからの生成は反映状況つき(app: Any, pid: str) -> None:
    status, body = post(app, pid, generate_body(bullet_points=["春", "音楽"], candidate_count=2))
    assert status == 200 and len(body["candidates"]) == 2
    assert body["generation_mode"] == "from_bullets"
    assert all(len(c["bullet_reflections"]) == 2 for c in body["candidates"])


def test_参考にする_candidate_が見つからないと_400_でキーを保持しない(
    table: Any,  # noqa: F811
) -> None:
    app = create_app(make_dispatcher(table))
    pid = new_project(app)
    bad = generate_body(reference_messages=[{"candidate_id": "no-such"}])
    status, body = post(app, pid, bad, key="k-ref")
    assert status == 400 and body["error_code"] == "reference_not_found"
    assert body["job_id"] is None
    item = table.get_item(Key={"PK": idem_partition_key("client-1", "k-ref"), "SK": "IDEM"})
    assert "Item" not in item  # 要件 15.9
    ok_status, _ = post(app, pid, generate_body(), key="k-ref")
    assert ok_status == 200


def test_参考文は同じ_project_の_candidate_だけ(app: Any, pid: str) -> None:
    _, first = post(app, pid, generate_body(candidate_count=1))
    cid = first["candidates"][0]["candidate_id"]
    other = new_project(app, name="別の企画")
    status, body = post(app, other, generate_body(reference_messages=[{"candidate_id": cid}]))
    assert (status, body["error_code"]) == (400, "reference_not_found")
    status, body = post(
        app,
        pid,
        generate_body(reference_messages=[{"candidate_id": cid}, {"body": "直接指定の手本"}]),
    )
    assert status == 200
    methods = [(r["method"], r["candidate_id"]) for r in body["reference_messages"]]
    assert methods == [("candidate_id", cid), ("direct", None)]
    assert body["reference_messages"][0]["body"] == first["candidates"][0]["body"]


def test_1_日の上限を超えると_429_でキーを保持しない(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table))
    pid = new_project(app)
    ok_status, _ = post(app, pid, generate_body(), key="k-q1", daily_job_limit="1")
    status, body = post(app, pid, generate_body(), key="k-q2", daily_job_limit="1")
    assert ok_status == 200
    assert status == 429 and body["error_code"] == "daily_quota_exceeded"
    assert body["retryable"] is False and "quota_reset_at" in body
    assert "Item" not in table.get_item(
        Key={"PK": idem_partition_key("client-1", "k-q2"), "SK": "IDEM"}
    )
    # 作成済みの Job の再送は数えない
    replay_status, _ = post(app, pid, generate_body(), key="k-q1", daily_job_limit="1")
    assert replay_status == 200


def test_同時に届いた同じリクエストは_すべて同じ_job_id_を返す(table: Any) -> None:  # noqa: F811
    gate = threading.Event()
    model = CountingModel(gate)
    app = create_app(make_dispatcher(table, model))
    pid = new_project(app)
    gate_timer = threading.Timer(0.5, gate.set)
    gate_timer.start()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(post, app, pid, generate_body(), "k-race") for _ in range(4)]
            results = [f.result() for f in futures]
    finally:
        gate_timer.cancel()
        gate.set()
    assert {body["job_id"] for _, body in results} != {None}
    assert len({body["job_id"] for _, body in results}) == 1
    assert {status for status, _ in results} <= {200, 202}
    assert model.calls == 1


def test_モデルの設定を読めないと_ヘルスチェックと生成が_503(table: Any) -> None:  # noqa: F811
    app = create_app(
        make_dispatcher(table, ssm=FakeSsm(missing=(ENVIRON["PLATFORMS_PARAMETER_NAME"],)))
    )
    status, body = post(app, "prj_x", generate_body())
    health = app.resolve(make_event("GET", "/health", authorizer=None), None)  # type: ignore[arg-type]
    assert status == 503 and body["error_code"] == "service_unavailable"
    assert health["statusCode"] == 503


def test_sync_timeout_の範囲と既定() -> None:
    assert parse_sync_timeout(None) == 25.0
    assert parse_sync_timeout("20") == 20.0
    assert parse_sync_timeout("60") == 60.0
    for bad in ("19", "61", "abc"):
        with pytest.raises(ValueError):
            parse_sync_timeout(bad)


def test_sync_timeout_の設定が不正なら起動の失敗として_503(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table, environ={"SYNC_TIMEOUT_SECONDS": "5"}))
    status, body = post(app, "prj_x", generate_body())
    assert status == 503 and body["error_code"] == "service_unavailable"


# ---- 入力の検証 ----


@pytest.mark.parametrize(
    "retired",
    [
        {"event_info": {"event_name": "春"}},
        {"project_context": {"name": "x"}},
        {"fixed_hashtags": ["a"]},
        {"allow_additional_hashtags": True},
        {"reserved_length": 10},
        {"include_event_url": "omit"},
        {"content_instruction": "x"},
        {"style_instruction": "x"},
        {"schedule_tentative": True},
        {"related_urls": []},
        {"generation_mode": "generate"},
        {"message_type": "sns_post"},
        {"delivery_mode": "sync"},
    ],
)
def test_廃止した項目を送ると_400_invalid_request(app: Any, pid: str, retired: dict) -> None:
    status, body = post(app, pid, generate_body(**retired))
    assert status == 400
    assert body["error_code"] == "invalid_request"
    assert [e["field"] for e in body["errors"]] == list(retired)


def test_instruction_は_generate_と_from_bullets_で必須(app: Any, pid: str) -> None:
    status, body = post(app, pid, {})
    assert (status, [e["field"] for e in body["errors"]]) == (400, ["instruction"])
    status, body = post(app, pid, {"bullet_points": ["a"]})
    assert (status, [e["field"] for e in body["errors"]]) == (400, ["instruction"])


def test_bullet_points_と_draft_message_は同時に指定できない(app: Any, pid: str) -> None:
    status, body = post(app, pid, {"bullet_points": ["a"], "draft_message": "b"})
    assert status == 400 and body["error_code"] == "invalid_request"


def test_max_length_は_platform_の上限より小さくなければ_400(app: Any, pid: str) -> None:
    status, body = post(app, pid, generate_body(max_length=280))
    assert status == 400
    assert [e["field"] for e in body["errors"]] == ["max_length"]


def test_max_length_の分だけ上限が下がる(app: Any, pid: str) -> None:
    _, plain = post(app, pid, generate_body(candidate_count=1))
    assert plain["candidates"][0]["length"] > 10
    # モックは上限に収まる短い本文を返す
    status, body = post(app, pid, generate_body(candidate_count=1, max_length=10))
    assert status == 200
    assert body["candidates"][0]["length"] <= 10


def test_ヘッダの_idempotency_key_が長すぎると_400(app: Any, pid: str) -> None:
    status, body = post(app, pid, generate_body(), key="k" * 256)
    assert status == 400
    assert [e["field"] for e in body["errors"]] == ["Idempotency-Key"]


# ---- Project と Event の確認、削除 ----


def test_存在しない_project_は_404_別の_owner_と別の_client_からも_404(app: Any, pid: str) -> None:
    assert post(app, "prj_none", generate_body())[0] == 404
    assert post(app, pid, generate_body(), owner="owner-2")[0] == 404
    assert call(app, "POST", f"/v1/projects/{pid}/generation-jobs", {}, **{})[0] == 400
    status, body = call(
        app,
        "POST",
        f"/v1/projects/{pid}/generation-jobs",
        generate_body(),
        api_client_id="client-2",
    )
    assert (status, body["error_code"]) == (404, "not_found")


def test_存在しない_event_を指定すると_400_reference_not_found(app: Any, pid: str) -> None:
    status, body = post(app, pid, generate_body(event_id="evt_none"))
    assert (status, body["error_code"]) == (400, "reference_not_found")
    assert [e["field"] for e in body["errors"]] == ["event_id"]
    # 別の Project の Event も指定できない
    other = new_project(app, name="別の企画")
    foreign = new_event(app, other)
    assert post(app, pid, generate_body(event_id=foreign))[0] == 400


def test_project_を削除すると_配下がすべての操作から見えなくなる(app: Any, pid: str) -> None:
    _, done = post(app, pid, generate_body(candidate_count=1))
    job_id = done["job_id"]
    cid = done["candidates"][0]["candidate_id"]
    assert call(app, "DELETE", f"/v1/projects/{pid}")[0] == 204
    base = f"/v1/projects/{pid}"
    assert get(app, f"{base}/generation-jobs/{job_id}")[0] == 404
    assert get(app, f"{base}/candidates")[0] == 404
    assert get(app, f"{base}/candidates/{cid}")[0] == 404
    assert post(app, pid, generate_body())[0] == 404
    status, _ = call(app, "POST", f"{base}/generation-jobs/{job_id}/regenerations", {})
    assert status == 404


def test_event_を削除しても_event_指定の生成履歴は残る(app: Any, pid: str) -> None:
    event_id = new_event(app, pid)
    _, done = post(app, pid, generate_body(event_id=event_id, candidate_count=2))
    assert call(app, "DELETE", f"/v1/projects/{pid}/events/{event_id}")[0] == 204
    status, page = get(app, f"/v1/projects/{pid}/candidates", query={"event_id": event_id})
    assert status == 200
    assert {i["candidate_id"] for i in page["items"]} == {
        c["candidate_id"] for c in done["candidates"]
    }
    assert {i["event_id"] for i in page["items"]} == {event_id}
    status, job = get(app, f"/v1/projects/{pid}/generation-jobs/{done['job_id']}")
    assert (status, job["event_id"]) == (200, event_id)
    # 削除した Event を指定した新しい生成と再生成は 400
    assert post(app, pid, generate_body(event_id=event_id))[0] == 400
    status, body = call(
        app, "POST", f"/v1/projects/{pid}/generation-jobs/{done['job_id']}/regenerations", {}
    )
    assert (status, body["error_code"]) == (400, "reference_not_found")


def test_owner_の削除の後は_生成の履歴も見えない(app: Any, pid: str) -> None:
    _, done = post(app, pid, generate_body(candidate_count=1))
    status, body = call(app, "DELETE", f"/v1/owners/{OWNER}")
    assert status == 202 and body["owner_id"] == OWNER
    assert get(app, f"/v1/projects/{pid}/generation-jobs/{done['job_id']}")[0] == 404
    assert get(app, f"/v1/projects/{pid}/candidates")[0] == 404
    # 他の Owner の Project には影響しない
    other = new_project(app, owner="owner-2")
    assert post(app, other, generate_body(), owner="owner-2")[0] == 200


def test_パスの_id_の形が不正なら_404(app: Any, pid: str) -> None:
    long_id = "x" * 129
    assert get(app, f"/v1/projects/{pid}/generation-jobs/{long_id}")[0] == 404
    assert get(app, f"/v1/projects/{long_id}/candidates")[0] == 404
    assert post(app, long_id, generate_body())[0] == 404


# ---- 履歴 ----


def test_履歴は_event_platform_キーワードで絞り込み_ページングできる(app: Any, pid: str) -> None:
    event_id = new_event(app, pid)
    post(app, pid, generate_body(event_id=event_id, candidate_count=2))
    post(app, pid, generate_body(candidate_count=3))
    status, everything = get(app, f"/v1/projects/{pid}/candidates", query={"limit": "100"})
    assert status == 200 and len(everything["items"]) == 5
    _, with_event = get(app, f"/v1/projects/{pid}/candidates", query={"event_id": event_id})
    assert len(with_event["items"]) == 2
    _, by_keyword = get(app, f"/v1/projects/{pid}/candidates", query={"q": "お知らせ"})
    assert len(by_keyword["items"]) == 5
    _, none = get(app, f"/v1/projects/{pid}/candidates", query={"platform": "instagram"})
    assert none["items"] == []
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        query = {"limit": "2", **({} if cursor is None else {"cursor": cursor})}
        _, page = get(app, f"/v1/projects/{pid}/candidates", query=query)
        seen.extend(i["candidate_id"] for i in page["items"])
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    assert seen == [i["candidate_id"] for i in everything["items"]]


def test_履歴の検索条件が不正なら_400(app: Any, pid: str) -> None:
    for query in ({"limit": "0"}, {"created_from": "2026-01-01"}, {"cursor": "x.y"}):
        status, body = get(app, f"/v1/projects/{pid}/candidates", query=query)
        assert (status, body["error_code"]) == (400, "invalid_request")


# ---- Sync_Timeout ----


def make_service(table: Any, model: GenerationModel, timeout: float) -> GenerationJobService:  # noqa: F811
    return GenerationJobService(
        DynamoJobRepository(table),
        DynamoProjectRepository(table),
        SsmCatalogSource(
            FakeSsm(),
            platforms_parameter=ENVIRON["PLATFORMS_PARAMETER_NAME"],
            style_presets_parameter=ENVIRON["STYLE_PRESETS_PARAMETER_NAME"],
        ),
        model,
        DynamoIdempotencyStore(table),
        DynamoQuotaStore(table),
        config=JobServiceConfig(sync_timeout_seconds=timeout),
        clock=lambda: datetime.now(UTC),
    )


def validated(**extra: Any) -> GenerationRequest:
    catalog = SsmCatalogSource(
        FakeSsm(),
        platforms_parameter=ENVIRON["PLATFORMS_PARAMETER_NAME"],
        style_presets_parameter=ENVIRON["STYLE_PRESETS_PARAMETER_NAME"],
    )
    return validate_generation_request(generate_body(**extra), build_validation_context(catalog))


def make_project(table: Any) -> str:  # noqa: F811
    return new_project(create_app(make_dispatcher(table)))


@contextmanager
def released(gate: threading.Event) -> Iterator[None]:
    try:
        yield
    finally:
        gate.set()


def join_workers() -> None:
    for thread in threading.enumerate():
        if thread.name.startswith("generation-"):
            thread.join(timeout=5)


def test_タイムアウトは_504_で_job_を_timeout_にし_後から終わった結果を保存しない(
    table: Any,  # noqa: F811
) -> None:
    pid = make_project(table)
    gate = threading.Event()
    service = make_service(table, CountingModel(gate), timeout=0.3)
    repo = DynamoJobRepository(table, cursor_secret=b"s")
    scope = Scope("client-1", OWNER)
    caller = CallerContext(api_client_id="client-1")
    with released(gate):
        with pytest.raises(ApiError) as raised:
            service.create(caller, OWNER, pid, "k-timeout", validated())
        error = raised.value.error
        assert (error.error_code, error.retryable) == (ErrorCode.TIMEOUT, True)
        assert error.job_id is not None
        assert raised.value.http_status == 504
        job = repo.get_job(scope, pid, error.job_id)
        assert job is not None and job.status is JobStatus.FAILED
        assert job.error is not None and job.error.error_code is ErrorCode.TIMEOUT
        gate.set()  # 生成が後から終わる
        join_workers()
    # 状態は failed（timeout）のまま。投稿文は取得にも履歴にも現れない（要件 16.7）
    job = repo.get_job(scope, pid, error.job_id)
    assert job is not None and job.status is JobStatus.FAILED
    assert repo.list_job_candidates(scope, pid, error.job_id) == []
    assert repo.search_candidates(scope, pid).items == ()


def test_タイムアウト後の同じキーの再送は_新しい試行になる(table: Any) -> None:  # noqa: F811
    pid = make_project(table)
    gate = threading.Event()
    caller = CallerContext(api_client_id="client-1")
    with released(gate):
        with pytest.raises(ApiError) as raised:
            make_service(table, CountingModel(gate), timeout=0.2).create(
                caller, OWNER, pid, "k-retry", validated()
            )
        first_job = raised.value.error.job_id
        gate.set()
    response = make_service(table, CountingModel(), timeout=5).create(
        caller, OWNER, pid, "k-retry", validated()
    )
    assert response.status == 200
    assert response.body["job_id"] != first_job


def test_ログとメトリクスの記録は_ヘルスチェックを除く(table: Any, capsys: Any) -> None:  # noqa: F811
    buffer = StringIO()
    configure_logging("message_api", stream=buffer)
    try:
        app = create_app(make_dispatcher(table))
        pid = new_project(app, name="秘密のプロジェクト名")
        put_info(app, pid, "秘密の項目", "秘密の値")
        _, body = post(app, pid, generate_body(instruction="秘密の指示", correlation_id="corr-log"))
        app.resolve(make_event("GET", "/health", authorizer=None), None)  # type: ignore[arg-type]
    finally:
        import logging

        logger = logging.getLogger("message_api")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        logger.propagate = True
    entries = [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]
    requests = [e for e in entries if e.get("message") == "request"]
    jobs = [e for e in requests if e["operation"] == "jobs:create"]
    assert [e["operation"] for e in requests] == ["projects:write", "info:write", "jobs:create"]
    entry = jobs[0]
    assert entry["http_status"] == 200
    assert entry["job_id"] == [body["job_id"]]
    assert entry["correlation_id"] == "corr-log"
    assert entry["api_client_id"] == "client-1"
    for secret in ("秘密のプロジェクト名", "秘密の項目", "秘密の値", "秘密の指示"):
        assert secret not in buffer.getvalue()  # 利用者の入力をログに出さない
    metrics = capsys.readouterr().out
    assert "RequestCount" in metrics and "InputTokens" in metrics


# ---- 再生成 ----


def regenerate(
    app: Any, pid: str, job_id: str, body: dict[str, Any] | None = None, **kwargs: Any
) -> tuple[int, dict[str, Any]]:
    return call(
        app,
        "POST",
        f"/v1/projects/{pid}/generation-jobs/{job_id}/regenerations",
        {"instruction": "短く"} if body is None else body,
        **kwargs,
    )


def test_再生成は_親_job_を引き継ぎ_元の_job_と_candidate_を変えない(app: Any, pid: str) -> None:
    _, parent = post(app, pid, generate_body())
    target = parent["candidates"][0]["candidate_id"]
    status, body = regenerate(
        app, pid, parent["job_id"], {"instruction": "短く", "candidate_id": target}, key="k-regen"
    )
    assert status == 200 and body["status"] == "succeeded"
    assert body["parent_job_id"] == parent["job_id"]
    assert body["job_id"] != parent["job_id"]
    assert body["instruction"] == parent["instruction"]  # 元の指示を引き継ぐ
    assert len(body["candidates"]) == 3
    # 既出の案と同じ本文を出さない（要件 11）
    assert not {c["body"] for c in body["candidates"]} & {c["body"] for c in parent["candidates"]}
    # 元の Job の応答は変わらない（要件 10.9）
    _, after = get(app, f"/v1/projects/{pid}/generation-jobs/{parent['job_id']}")
    assert after["candidates"] == parent["candidates"]
    # 同じキーと内容の再送は同じ結果になる
    again_status, again = regenerate(
        app, pid, parent["job_id"], {"instruction": "短く", "candidate_id": target}, key="k-regen"
    )
    assert again_status == 200 and again["job_id"] == body["job_id"]


def test_再生成の本文は空でもよく_元の入力を引き継ぐ(app: Any, pid: str) -> None:
    _, parent = post(app, pid, generate_body(candidate_count=2, bullet_points=["春", "音楽"]))
    status, body = regenerate(app, pid, parent["job_id"], {})
    assert status == 200
    assert body["generation_mode"] == "from_bullets"
    assert len(body["candidates"]) == 2


def test_再生成は_context_を最新の_info_から組み立てる(app: Any, pid: str) -> None:
    _, parent = post(app, pid, generate_body(candidate_count=1))
    assert parent["candidates"][0]["body"].startswith("[ctx p=0 ")
    put_info(app, pid, "会場", "中央公園")
    _, child = regenerate(app, pid, parent["job_id"], {})
    assert child["candidates"][0]["body"].startswith("[ctx p=1 ")
    assert child["context"]["included_counts"]["project_info"] == 1


def test_再生成の分岐_404_と_400_はキーを保持しない(app: Any, pid: str) -> None:
    status, body = regenerate(app, pid, "job-none", key="k-404")
    assert (status, body["error_code"]) == (404, "not_found")
    _, parent = post(app, pid, generate_body())
    status, body = regenerate(
        app, pid, parent["job_id"], {"candidate_id": "cand-other"}, key="k-400"
    )
    assert (status, body["error_code"]) == (400, "candidate_not_in_parent_job")
    # 他の Owner_ID と別の Project からは 404
    assert regenerate(app, pid, parent["job_id"], owner="owner-2")[0] == 404
    other = new_project(app, name="別の企画")
    assert regenerate(app, other, parent["job_id"])[0] == 404
    # 失敗した試行はキーを保持しないので、同じキーを別の正しい依頼に使える
    status, _ = regenerate(app, pid, parent["job_id"], key="k-400")
    assert status == 200


def test_再生成は元が未完了なら_409_で_retryable_を状態で決める(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table))
    pid = new_project(app)
    _, parent = post(app, pid, generate_body())
    repo = DynamoJobRepository(table)
    scope = Scope("client-1", OWNER)
    job = repo.get_job(scope, pid, parent["job_id"])
    assert job is not None
    for status, retryable in ((JobStatus.PROCESSING, True), (JobStatus.QUEUED, True)):
        repo.put_job(scope, replace(job, status=status), ttl_days=1)
        code, body = regenerate(app, pid, parent["job_id"])
        assert (code, body["error_code"], body["retryable"]) == (
            409,
            "parent_job_not_succeeded",
            retryable,
        )
    failed = replace(job, status=JobStatus.FAILED, error=build_error(ErrorCode.INTERNAL_ERROR, "x"))
    repo.put_job(scope, failed, ttl_days=1)
    code, body = regenerate(app, pid, parent["job_id"])
    assert (code, body["retryable"]) == (409, False)


def test_再生成の_reference_not_found_は_添字つきで_400(app: Any, pid: str) -> None:
    _, parent = post(app, pid, generate_body())
    refs = [{"body": "手本"}, {"candidate_id": "cand-missing"}]
    status, body = regenerate(app, pid, parent["job_id"], {"reference_messages": refs})
    assert (status, body["error_code"]) == (400, "reference_not_found")
    assert body["errors"][0]["field"] == "reference_messages[1].candidate_id"


def test_再生成の廃止した項目は_400(app: Any, pid: str) -> None:
    _, parent = post(app, pid, generate_body())
    status, body = regenerate(app, pid, parent["job_id"], {"additional_instruction": "短く"})
    assert (status, body["error_code"]) == (400, "invalid_request")


def test_再生成のタイムアウトは_504(table: Any) -> None:  # noqa: F811
    pid = make_project(table)
    caller = CallerContext(api_client_id="client-1")
    parent = make_service(table, CountingModel(), timeout=5).create(
        caller, OWNER, pid, "k-p5", validated()
    )
    gate = threading.Event()
    service = make_service(table, CountingModel(gate), timeout=0.2)
    with released(gate):
        with pytest.raises(ApiError) as raised:
            service.regenerate(
                caller,
                OWNER,
                pid,
                parent.body["job_id"],
                "k-r5",
                RegenerationRequest(instruction="短く"),
            )
        assert raised.value.http_status == 504
        assert raised.value.error.error_code is ErrorCode.TIMEOUT
        gate.set()
        join_workers()


def test_再生成も_1_日の作成上限に数える(table: Any) -> None:  # noqa: F811
    pid = make_project(table)
    caller = CallerContext(api_client_id="client-1", daily_job_limit=1)
    service = make_service(table, CountingModel(), timeout=5)
    parent = service.create(caller, OWNER, pid, "k-p6", validated())
    with pytest.raises(ApiError) as raised:
        service.regenerate(caller, OWNER, pid, parent.body["job_id"], "k-r6", RegenerationRequest())
    assert raised.value.error.error_code is ErrorCode.DAILY_QUOTA_EXCEEDED
