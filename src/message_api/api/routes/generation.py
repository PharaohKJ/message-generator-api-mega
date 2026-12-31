"""生成・再生成・Generation_Job の取得・Candidate の検索と取得のルート（旧い形のまま）。

Project 配下への作り直しは後続の変更で行う。
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    check_path_id,
    note_correlation_id,
    observed,
    read_caller,
    read_json_body,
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

    @app.post("/v1/generation-jobs")
    @observed(app, JOBS_CREATE)
    def create_generation_job() -> Response:
        caller = read_caller(event())
        payload = read_json_body(event())
        note_correlation_id(payload)
        request = validate_generation_request(payload, dispatcher.validation_context(caller))
        return respond(dispatcher.create_generation_job(caller, request))

    @app.get("/v1/generation-jobs/<job_id>")
    @observed(app, JOBS_READ)
    def get_generation_job(job_id: str) -> Response:
        caller = read_caller(event())
        return respond(dispatcher.get_generation_job(caller, check_path_id("job_id", job_id)))

    @app.post("/v1/generation-jobs/<job_id>/regenerations")
    @observed(app, JOBS_REGENERATE)
    def create_regeneration(job_id: str) -> Response:
        caller = read_caller(event())
        check_path_id("job_id", job_id)
        payload = read_json_body(event())
        note_correlation_id(payload)
        request = validate_regeneration_request(payload, dispatcher.validation_context(caller))
        return respond(dispatcher.create_regeneration(caller, job_id, request))

    @app.get("/v1/candidates")
    @observed(app, CANDIDATES_READ)
    def search_candidates() -> Response:
        caller = read_caller(event())
        query = dict(app.current_event.query_string_parameters or {})
        return respond(dispatcher.search_candidates(caller, query))

    @app.get("/v1/candidates/<candidate_id>")
    @observed(app, CANDIDATES_READ)
    def get_candidate(candidate_id: str) -> Response:
        caller = read_caller(event())
        return respond(
            dispatcher.get_candidate(caller, check_path_id("candidate_id", candidate_id))
        )
