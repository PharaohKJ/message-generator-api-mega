"""Event の 6 操作のルート（Project 配下の 5 操作と、Owner 全体の Tag 検索）。"""

from __future__ import annotations

from aws_lambda_powertools.event_handler import APIGatewayRestResolver, Response

from message_api.api.dispatcher import Dispatcher
from message_api.api.route_support import (
    observed,
    read_caller,
    read_json_body,
    read_owner_id,
    read_query,
    resource_path_id,
    respond,
)
from message_api.api.validation_resources import (
    validate_event_create,
    validate_event_update,
    validate_list_query,
)
from message_api.domain.api_client import EVENTS_READ, EVENTS_WRITE


def register(app: APIGatewayRestResolver, dispatcher: Dispatcher) -> None:
    def event() -> dict[str, object]:
        return app.current_event.raw_event  # type: ignore[no-any-return]

    @app.post("/v1/projects/<project_id>/events")
    @observed(app, EVENTS_WRITE)
    def create_event(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_event_create(read_json_body(event()))
        return respond(
            dispatcher.create_event(caller, owner_id, resource_path_id(project_id), request)
        )

    @app.get("/v1/projects/<project_id>/events")
    @observed(app, EVENTS_READ)
    def list_events(project_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        query = validate_list_query(read_query(event()))
        return respond(
            dispatcher.list_events(caller, owner_id, resource_path_id(project_id), query)
        )

    @app.get("/v1/events")
    @observed(app, EVENTS_READ)
    def search_events() -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        query = validate_list_query(read_query(event()), require_tags=True)
        return respond(dispatcher.search_events(caller, owner_id, query))

    @app.get("/v1/projects/<project_id>/events/<event_id>")
    @observed(app, EVENTS_READ)
    def get_event(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.get_event(
                caller, owner_id, resource_path_id(project_id), resource_path_id(event_id)
            )
        )

    @app.patch("/v1/projects/<project_id>/events/<event_id>")
    @observed(app, EVENTS_WRITE)
    def update_event(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        request = validate_event_update(read_json_body(event()))
        return respond(
            dispatcher.update_event(
                caller,
                owner_id,
                resource_path_id(project_id),
                resource_path_id(event_id),
                request,
            )
        )

    @app.delete("/v1/projects/<project_id>/events/<event_id>")
    @observed(app, EVENTS_WRITE)
    def delete_event(project_id: str, event_id: str) -> Response:
        caller = read_caller(event())
        owner_id = read_owner_id(event())
        return respond(
            dispatcher.delete_event(
                caller, owner_id, resource_path_id(project_id), resource_path_id(event_id)
            )
        )
