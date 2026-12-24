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
from message_api.domain.enums import DeliveryMode, ErrorCode, JobStatus
from message_api.domain.errors import build_error
from message_api.infra.idempotency_store import DynamoIdempotencyStore, idem_partition_key
from message_api.infra.job_repository import DynamoJobRepository
from message_api.infra.mock_model import MockGenerationModel
from message_api.infra.quota_store import DynamoQuotaStore
from message_api.infra.ssm_catalog import SsmCatalogSource
from message_api.observability import configure_logging
from tests.integration.test_job_repository import TABLE_NAME, table  # noqa: F401
from tests.unit.test_api_routing import make_event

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


def authorizer(**extra: Any) -> dict[str, Any]:
    return {"api_client_id": "client-1", "allowed_operations": "", **extra}


def make_dispatcher(table: Any, model: GenerationModel | None = None, **kwargs: Any) -> Any:  # noqa: F811
    resource = boto3.resource("dynamodb", region_name="ap-northeast-1")
    return build_dispatcher(
        {**ENVIRON, **kwargs.pop("environ", {})},
        ssm_client=kwargs.pop("ssm", FakeSsm()),
        secrets_client=FakeSecrets(),
        dynamodb=resource,
        model=model,
    )


def post(app: Any, body: dict[str, Any], **auth: Any) -> tuple[int, dict[str, Any]]:
    event = make_event("POST", "/v1/generation-jobs", body=body, authorizer=authorizer(**auth))
    result = app.resolve(event, None)
    return result["statusCode"], json.loads(result["body"])


def get(app: Any, path: str, query: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    result = app.resolve(make_event("GET", path, query=query, authorizer=authorizer()), None)
    return result["statusCode"], json.loads(result["body"])


def generate_body(key: str, **extra: Any) -> dict[str, Any]:
    return {
        "generation_mode": "generate",
        "owner_id": "owner-1",
        "idempotency_key": key,
        "platform": "x",
        "event_info": {"event_ref": "ev-1", "event_name": "春の音楽祭"},
        **extra,
    }


@pytest.fixture
def app(table: Any) -> Any:  # noqa: F811
    return create_app(make_dispatcher(table))


def test_生成は_200_で候補を返し_取得と履歴が同じ内容になる(app: Any) -> None:
    status, body = post(app, generate_body("k-1", correlation_id="corr-1"))

    assert status == 200
    assert body["status"] == "succeeded"
    assert body["correlation_id"] == "corr-1"
    assert len(body["candidates"]) == 3
    assert all("春の音楽祭" in c["body"] for c in body["candidates"])

    # Job_ID による取得は、同期レスポンスと同じ件数・順序・内容（要件 2.11、17.9）
    got_status, got = get(app, f"/v1/generation-jobs/{body['job_id']}")
    assert got_status == 200
    assert got["candidates"] == body["candidates"]
    assert got["warnings"] == body["warnings"]
    assert got["status"] == "succeeded"

    # Message_History に現れ、1 件取得もできる（要件 8.12）
    _, page = get(app, "/v1/candidates", {"owner_id": "owner-1"})
    assert {i["candidate_id"] for i in page["items"]} == {
        c["candidate_id"] for c in body["candidates"]
    }
    first = body["candidates"][0]["candidate_id"]
    one_status, one = get(app, f"/v1/candidates/{first}")
    assert one_status == 200 and one["job_id"] == body["job_id"]


def test_同じキーと本文の再送は_生成せずに同じ結果を返す(table: Any) -> None:  # noqa: F811
    model = CountingModel()
    app = create_app(make_dispatcher(table, model))
    first_status, first = post(app, generate_body("k-replay"))
    second_status, second = post(app, generate_body("k-replay"))

    assert (first_status, second_status) == (200, 200)
    assert second["job_id"] == first["job_id"]
    assert second["candidates"] == first["candidates"]
    assert model.calls == 1


def test_同じキーで本文が違うと_409(app: Any) -> None:
    post(app, generate_body("k-conflict"))
    status, body = post(app, generate_body("k-conflict", platform="x", owner_id="owner-2"))

    assert status == 409
    assert body["error_code"] == "idempotency_key_conflict"
    assert body["retryable"] is False
    assert body["job_id"] is None


def test_項目の並び順だけが違う再送は_同じ本文として扱う(app: Any) -> None:
    body = generate_body("k-order")
    reordered = dict(reversed(list(body.items())))
    _, first = post(app, body)
    status, second = post(app, reordered)

    assert status == 200
    assert second["job_id"] == first["job_id"]


def test_failed_の再送は_retryable_false_なら同じエラー_true_なら新しい試行(app: Any) -> None:
    too_long = generate_body("k-too-long")
    too_long["event_info"] = {"event_name": "[mock:too_long] 春の音楽祭"}
    first_status, first = post(app, too_long)
    again_status, again = post(app, too_long)
    assert (first_status, first["error_code"]) == (422, "length_limit_unmet")
    assert (again_status, again["error_code"], again["job_id"]) == (
        422,
        "length_limit_unmet",
        first["job_id"],
    )

    flaky = generate_body("k-flaky")
    flaky["event_info"] = {"event_name": "[mock:unavailable] 春の音楽祭"}
    _, one = post(app, flaky)
    status, two = post(app, flaky)
    assert (one["error_code"], one["retryable"]) == ("model_unavailable", True)
    assert status == 503 and two["job_id"] != one["job_id"]  # 新しい試行（要件 15.6）


def test_失敗した_job_は取得でも同じエラーと空の候補になる(app: Any) -> None:
    body = generate_body("k-failed")
    body["event_info"] = {"event_name": "[mock:too_long] 春の音楽祭"}
    _, failed = post(app, body)
    _, got = get(app, f"/v1/generation-jobs/{failed['job_id']}")

    assert got["status"] == "failed"
    assert got["candidates"] == []
    assert got["error"]["error_code"] == failed["error_code"] == "length_limit_unmet"
    assert got["error"]["retryable"] is failed["retryable"] is False


def test_校正は変更一覧つきの_candidate_を_1_件返す(app: Any) -> None:
    status, body = post(
        app,
        {
            "generation_mode": "proofread",
            "owner_id": "owner-1",
            "idempotency_key": "k-proof",
            "platform": "x",
            "draft_message": "お知らせ\u3000\u3000です",
        },
    )

    assert status == 200
    assert body["proofread_level"] == "standard"
    [candidate] = body["candidates"]
    assert candidate["body"] == "お知らせ\u3000です"
    assert [c["kind"] for c in candidate["changes"]] == ["notation"]


def test_箇条書きからの生成は反映状況つき(app: Any) -> None:
    status, body = post(
        app,
        {
            "generation_mode": "from_bullets",
            "owner_id": "owner-1",
            "idempotency_key": "k-bullets",
            "platform": "x",
            "bullet_points": ["春", "音楽"],
            "candidate_count": 2,
        },
    )

    assert status == 200 and len(body["candidates"]) == 2
    assert all(len(c["bullet_reflections"]) == 2 for c in body["candidates"])


def test_参考にする_candidate_が見つからないと_400_でキーを保持しない(
    table: Any,  # noqa: F811
) -> None:
    app = create_app(make_dispatcher(table))
    bad = generate_body("k-ref", reference_messages=[{"candidate_id": "no-such"}])
    status, body = post(app, bad)

    assert status == 400 and body["error_code"] == "reference_not_found"
    assert body["job_id"] is None
    item = table.get_item(Key={"PK": idem_partition_key("client-1", "k-ref"), "SK": "IDEM"})
    assert "Item" not in item  # 要件 15.9
    # 同じキーで、本文が違っても 409 にならない
    ok_status, _ = post(app, generate_body("k-ref"))
    assert ok_status == 200


def test_参考にする_candidate_の本文と指定が_job_に記録される(app: Any) -> None:
    _, first = post(app, generate_body("k-first"))
    cid = first["candidates"][0]["candidate_id"]
    status, body = post(
        app,
        generate_body(
            "k-second",
            reference_messages=[{"candidate_id": cid}, {"body": "直接指定の手本"}],
            event_info={"event_name": "秋祭り"},
        ),
    )

    assert status == 200
    methods = [(r["method"], r["candidate_id"]) for r in body["reference_messages"]]
    assert methods == [("candidate_id", cid), ("direct", None)]
    assert body["reference_messages"][0]["body"] == first["candidates"][0]["body"]


def test_1_日の上限を超えると_429_でキーを保持しない(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table))
    ok_status, _ = post(app, generate_body("k-q1"), daily_job_limit="1")
    status, body = post(app, generate_body("k-q2"), daily_job_limit="1")

    assert ok_status == 200
    assert status == 429 and body["error_code"] == "daily_quota_exceeded"
    assert body["retryable"] is False and "quota_reset_at" in body
    assert "Item" not in table.get_item(
        Key={"PK": idem_partition_key("client-1", "k-q2"), "SK": "IDEM"}
    )
    # 作成済みの Job の再送は数えない
    replay_status, _ = post(app, generate_body("k-q1"), daily_job_limit="1")
    assert replay_status == 200


def test_同時に届いた同じリクエストは_すべて同じ_job_id_を返す(table: Any) -> None:  # noqa: F811
    gate = threading.Event()
    model = CountingModel(gate)
    app = create_app(make_dispatcher(table, model))
    gate_timer = threading.Timer(0.5, gate.set)
    gate_timer.start()
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(post, app, generate_body("k-race")) for _ in range(4)]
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
        make_dispatcher(
            table,
            ssm=FakeSsm(missing=(ENVIRON["PLATFORMS_PARAMETER_NAME"],)),
        )
    )
    status, body = post(app, generate_body("k-boot"))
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
    status, body = post(app, generate_body("k-bad-timeout"))
    assert status == 503 and body["error_code"] == "service_unavailable"


# ---- Sync_Timeout ----


def make_service(table: Any, model: GenerationModel, timeout: float) -> GenerationJobService:  # noqa: F811
    return GenerationJobService(
        DynamoJobRepository(table),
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


def validated(key: str, **extra: Any) -> GenerationRequest:
    service_catalog = SsmCatalogSource(
        FakeSsm(),
        platforms_parameter=ENVIRON["PLATFORMS_PARAMETER_NAME"],
        style_presets_parameter=ENVIRON["STYLE_PRESETS_PARAMETER_NAME"],
    )
    return validate_generation_request(
        generate_body(key, **extra), build_validation_context(service_catalog)
    )


@contextmanager
def released(gate: threading.Event) -> Iterator[None]:
    try:
        yield
    finally:
        gate.set()


def test_タイムアウトは_504_で_job_を_timeout_にし_後から終わった結果を保存しない(
    table: Any,  # noqa: F811
) -> None:
    gate = threading.Event()
    model = CountingModel(gate)
    service = make_service(table, model, timeout=0.3)
    repo = DynamoJobRepository(table)
    caller = CallerContext(api_client_id="client-1")

    with released(gate):
        with pytest.raises(Exception) as raised:
            service.create(caller, validated("k-timeout"))
        error = raised.value.error  # type: ignore[attr-defined]
        assert (error.error_code, error.retryable) == (ErrorCode.TIMEOUT, True)
        assert error.job_id is not None
        assert raised.value.http_status == 504  # type: ignore[attr-defined]

        job = repo.get_job(error.job_id, "client-1")
        assert job is not None and job.status is JobStatus.FAILED
        assert job.error is not None and job.error.error_code is ErrorCode.TIMEOUT

        gate.set()  # 生成が後から終わる
        for thread in threading.enumerate():
            if thread.name.startswith("generation-"):
                thread.join(timeout=5)

    # 状態は failed（timeout）のまま。投稿文は取得にも履歴にも現れない（要件 16.7）
    job = repo.get_job(error.job_id, "client-1")
    assert job is not None and job.status is JobStatus.FAILED
    assert repo.list_job_candidates("client-1", "owner-1", error.job_id) == []
    assert repo.search_candidates("client-1", "owner-1").items == ()


def test_タイムアウト後の同じキーの再送は_新しい試行になる(table: Any) -> None:  # noqa: F811
    gate = threading.Event()
    slow = CountingModel(gate)
    caller = CallerContext(api_client_id="client-1")
    with released(gate):
        with pytest.raises(Exception) as raised:
            make_service(table, slow, timeout=0.2).create(caller, validated("k-retry"))
        first_job = raised.value.error.job_id  # type: ignore[attr-defined]
        gate.set()

    response = make_service(table, CountingModel(), timeout=5).create(caller, validated("k-retry"))

    assert response.status == 200
    assert response.body["job_id"] != first_job


def test_ログとメトリクスの記録は_ヘルスチェックを除く(table: Any, capsys: Any) -> None:  # noqa: F811
    buffer = StringIO()
    configure_logging("message_api", stream=buffer)
    try:
        app = create_app(make_dispatcher(table))
        _, body = post(app, generate_body("k-log", correlation_id="corr-log"))
        app.resolve(make_event("GET", "/health", authorizer=None), None)  # type: ignore[arg-type]
    finally:
        import logging

        logger = logging.getLogger("message_api")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
        logger.propagate = True

    entries = [json.loads(line) for line in buffer.getvalue().splitlines() if line.startswith("{")]
    requests = [e for e in entries if e.get("message") == "request"]
    assert [e["operation"] for e in requests] == ["jobs:create"]
    entry = requests[0]
    assert entry["http_status"] == 200
    assert entry["job_id"] == [body["job_id"]]
    assert entry["correlation_id"] == "corr-log"
    assert entry["api_client_id"] == "client-1"
    assert "春の音楽祭" not in buffer.getvalue()  # 利用者の入力をログに出さない
    metrics = capsys.readouterr().out
    assert "RequestCount" in metrics and "InputTokens" in metrics


def regenerate(app: Any, job_id: str, key: str, **extra: Any) -> tuple[int, dict[str, Any]]:
    body = {
        "owner_id": "owner-1",
        "idempotency_key": key,
        "additional_instruction": "短く",
        **extra,
    }
    event = make_event(
        "POST",
        f"/v1/generation-jobs/{job_id}/regenerations",
        body=body,
        authorizer=authorizer(),
    )
    result = app.resolve(event, None)
    return result["statusCode"], json.loads(result["body"])


def test_再生成は_親_job_を引き継ぎ_元の_job_と_candidate_を変えない(app: Any) -> None:
    _, parent = post(app, generate_body("k-parent"))
    target = parent["candidates"][0]["candidate_id"]

    status, body = regenerate(app, parent["job_id"], "k-regen", candidate_id=target)

    assert status == 200 and body["status"] == "succeeded"
    assert body["parent_job_id"] == parent["job_id"]
    assert body["job_id"] != parent["job_id"]
    assert len(body["candidates"]) == 3
    # 既出の案と同じ本文を出さない（要件 11）
    assert not {c["body"] for c in body["candidates"]} & {c["body"] for c in parent["candidates"]}
    # 元の Job の応答は変わらない（要件 10.9）
    _, after = get(app, f"/v1/generation-jobs/{parent['job_id']}")
    assert after["candidates"] == parent["candidates"]

    # 同じキーと本文の再送は同じ結果になる
    again_status, again = regenerate(app, parent["job_id"], "k-regen", candidate_id=target)
    assert again_status == 200 and again["job_id"] == body["job_id"]


def test_再生成の分岐_404_と_400_はキーを保持しない(app: Any) -> None:
    status, body = regenerate(app, "job-none", "k-404")
    assert (status, body["error_code"]) == (404, "not_found")

    _, parent = post(app, generate_body("k-parent2"))
    status, body = regenerate(app, parent["job_id"], "k-400", candidate_id="cand-other")
    assert (status, body["error_code"]) == (400, "candidate_not_in_parent_job")

    # 他の Owner_ID は 404
    status, body = regenerate(app, parent["job_id"], "k-owner", owner_id="owner-2")
    assert (status, body["error_code"]) == (404, "not_found")

    # 失敗した試行はキーを保持しないので、同じキーを別の正しい依頼に使える
    status, _ = regenerate(app, parent["job_id"], "k-400")
    assert status == 200


def test_再生成は元が未完了なら_409_で_retryable_を状態で決める(table: Any) -> None:  # noqa: F811
    app = create_app(make_dispatcher(table))
    _, parent = post(app, generate_body("k-parent3"))
    repo = DynamoJobRepository(table)
    job = repo.get_job(parent["job_id"], "client-1")
    assert job is not None
    for status, retryable in ((JobStatus.PROCESSING, True), (JobStatus.QUEUED, True)):
        repo.put_job("client-1", "owner-1", replace(job, status=status), ttl_days=1)
        code, body = regenerate(app, parent["job_id"], f"k-{status.value}")
        assert (code, body["error_code"], body["retryable"]) == (
            409,
            "parent_job_not_succeeded",
            retryable,
        )
    failed = replace(
        job,
        status=JobStatus.FAILED,
        error=build_error(ErrorCode.INTERNAL_ERROR, "x"),
    )
    repo.put_job("client-1", "owner-1", failed, ttl_days=1)
    code, body = regenerate(app, parent["job_id"], "k-failed")
    assert (code, body["retryable"]) == (409, False)


def test_再生成の_reference_not_found_は_添字つきで_400(app: Any) -> None:
    _, parent = post(app, generate_body("k-parent4"))
    refs = [{"body": "手本"}, {"candidate_id": "cand-missing"}]
    status, body = regenerate(app, parent["job_id"], "k-ref", reference_messages=refs)
    assert (status, body["error_code"]) == (400, "reference_not_found")
    assert body["errors"][0]["field"] == "reference_messages[1].candidate_id"


def test_再生成のタイムアウトは_504(table: Any) -> None:  # noqa: F811
    caller = CallerContext(api_client_id="client-1")
    parent = make_service(table, CountingModel(), timeout=5).create(caller, validated("k-p5"))
    gate = threading.Event()
    service = make_service(table, CountingModel(gate), timeout=0.2)
    request = RegenerationRequest(
        owner_id="owner-1",
        idempotency_key="k-r5",
        additional_instruction="短く",
        delivery_mode=DeliveryMode.SYNC,
    )
    with released(gate):
        with pytest.raises(Exception) as raised:
            service.regenerate(caller, parent.body["job_id"], request)
        assert raised.value.http_status == 504  # type: ignore[attr-defined]
        assert raised.value.error.error_code is ErrorCode.TIMEOUT  # type: ignore[attr-defined]
        gate.set()
        for thread in threading.enumerate():
            if thread.name.startswith("generation-"):
                thread.join(timeout=5)


def test_再生成も_1_日の作成上限に数える(table: Any) -> None:  # noqa: F811
    caller = CallerContext(api_client_id="client-1", daily_job_limit=1)
    service = make_service(table, CountingModel(), timeout=5)
    parent = service.create(caller, validated("k-p6"))
    request = RegenerationRequest(
        owner_id="owner-1",
        idempotency_key="k-r6",
        additional_instruction="短く",
        delivery_mode=DeliveryMode.SYNC,
    )
    with pytest.raises(Exception) as raised:
        service.regenerate(caller, parent.body["job_id"], request)
    assert raised.value.error.error_code is ErrorCode.DAILY_QUOTA_EXCEEDED  # type: ignore[attr-defined]


def test_固定ハッシュタグは全ての案の本文に入り_それ以外は増えない(app: Any) -> None:
    status, body = post(
        app, generate_body("k-fixed", fixed_hashtags=["BuriKaigi", "#懇親会"], candidate_count=2)
    )
    assert status == 200
    for candidate in body["candidates"]:
        assert set(candidate["hashtags"]) == {"#BuriKaigi", "#懇親会"}


def test_固定ハッシュタグが_platform_の上限を超えると_400(app: Any) -> None:
    tags = [f"tag{i}" for i in range(6)]  # X の上限は 5 個
    status, body = post(app, generate_body("k-fixed-many", fixed_hashtags=tags))
    assert status == 400
    assert body["error_code"] == "invalid_request"
    assert [e["field"] for e in body["errors"]] == ["fixed_hashtags"]


def test_reserved_length_は_platform_の上限より小さくなければ_400(app: Any) -> None:
    status, body = post(app, generate_body("k-reserved-big", reserved_length=280))
    assert status == 400
    assert [e["field"] for e in body["errors"]] == ["reserved_length"]


def test_reserved_length_の分だけ上限が下がる(app: Any) -> None:
    _, plain = post(app, generate_body("k-no-reserved", candidate_count=1))
    assert plain["candidates"][0]["length"] > 10
    # 上限は 280 - 270 = 10 文字。モックは上限に収まる短い本文を返す
    status, body = post(app, generate_body("k-reserved", candidate_count=1, reserved_length=270))
    assert status == 200
    assert body["candidates"][0]["length"] <= 10


def test_プロジェクト情報つきの生成は成功する(app: Any) -> None:
    project = {
        "name": "BuriKaigi",
        "related_urls": [{"label": "公式", "url": "https://example.com/"}],
    }
    status, body = post(app, generate_body("k-project", project_context=project))
    assert status == 200
    job = get(app, f"/v1/generation-jobs/{body['job_id']}")[1]
    assert job["status"] == "succeeded"
