"""生成・再生成・Generation_Job の取得・Candidate（生成履歴）の検索と取得のルート。

すべて Project 配下（``/v1/projects/{project_id}/...``）。``owner_id`` はクエリ、
``Idempotency-Key`` は任意のヘッダ。パスの ID の形が不正なものは、存在しないものと同じ 404 にする。
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    note_correlation_id,
    observed,
    read_caller,
    read_idempotency_key,
    read_json_body,
    read_owner_id,
    read_query,
    resource_path_id,
    respond,
)
from message_api.api.validation import validate_generation_request, validate_regeneration_request
from message_api.domain.api_client import (
    CANDIDATES_READ,
    JOBS_CREATE,
    JOBS_READ,
    JOBS_REGENERATE,
)


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    def event() -> dict[str, object]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    @app.post("/v1/projects/<project_id>/generation-jobs")
    @observed(app, JOBS_CREATE)
    def create_generation_job(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        idempotency_key = read_idempotency_key(event())
        payload = read_json_body(event())
        note_correlation_id(payload)
        request = validate_generation_request(payload, dispatcher.validation_context(caller))
        return respond(
            dispatcher.create_generation_job(
                caller, owner_id, resource_path_id(project_id), idempotency_key, request
            )
        )

    @app.get("/v1/projects/<project_id>/generation-jobs/<job_id>")
    @observed(app, JOBS_READ)
    def get_generation_job(project_id: str, job_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_generation_job(
                caller, owner_id, resource_path_id(project_id), resource_path_id(job_id)
            )
        )

    @app.post("/v1/projects/<project_id>/generation-jobs/<job_id>/regenerations")
    @observed(app, JOBS_REGENERATE)
    def create_regeneration(project_id: str, job_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        idempotency_key = read_idempotency_key(event())
        payload = read_json_body(event())
        note_correlation_id(payload)
        request = validate_regeneration_request(payload, dispatcher.validation_context(caller))
        return respond(
            dispatcher.create_regeneration(
                caller,
                owner_id,
                resource_path_id(project_id),
                resource_path_id(job_id),
                idempotency_key,
                request,
            )
        )

    @app.get("/v1/projects/<project_id>/candidates")
    @observed(app, CANDIDATES_READ)
    def search_candidates(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.search_candidates(
                caller, owner_id, resource_path_id(project_id), read_query(event())
            )
        )

    @app.get("/v1/projects/<project_id>/candidates/<candidate_id>")
    @observed(app, CANDIDATES_READ)
    def get_candidate(project_id: str, candidate_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_candidate(
                caller, owner_id, resource_path_id(project_id), resource_path_id(candidate_id)
            )
        )
